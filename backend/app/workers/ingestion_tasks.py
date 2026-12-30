"""Background document processing.

`process_document` drives `Document.status`: `uploaded` -> `processing` ->
`ready`. A transient failure leaves the document in `processing` while Celery
retries; once the task fails for good it becomes `failed`, with an `error_reason`.

A document deleted meanwhile must not keep vectors. `DELETE /api/documents/{id}`
marks it `deleting` before removing its vectors, so vectors stored before the
mark are removed there, and vectors stored after it are removed here: every run
checks the document again after its last write.

`index_table_rows` makes a spreadsheet's rows searchable by meaning once
`process_document` has stored them. Like column profiling it doesn't touch the
status: a spreadsheet whose rows could not be indexed is still `ready`, and its
values can still be looked up.

This module is the worker's composition root: it resolves the interfaces the
pipeline needs through their factories, and never names a concrete backend.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID

from app.core.config import get_config_service
from app.core.embedding_provider_factory import get_embedding_provider_factory
from app.core.repository_factory import get_repository_factory
from app.core.storage_factory import get_storage_factory
from app.core.vector_store_factory import get_vector_store_factory
from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.ingestion.errors import DocumentNotFoundError, UnsupportedFileTypeError
from app.domain.ingestion.repository import IDocumentRepository
from app.domain.processing import (
    BaseProcessingPipeline,
    ChunkingSettings,
    EmbeddingProviderError,
    InvalidChunkingConfigError,
    RowIndexer,
    TabularProcessingPipeline,
    TextProcessingPipeline,
    VectorDimensionMismatchError,
    VectorStoreError,
)
from app.workers.async_bridge import run_async
from app.workers.celery_app import RETRY_KWARGS, DeadLetterTask, celery_app
from app.workers.tabular_tasks import profile_columns

logger = logging.getLogger(__name__)

#: Errors whose message never holds credentials or document content.
_SAFE_TO_STORE: tuple[type[Exception], ...] = (
    EmbeddingProviderError,
    InvalidChunkingConfigError,
    UnsupportedFileTypeError,
    VectorStoreError,
)


async def _build_pipeline() -> TextProcessingPipeline:
    config_service = get_config_service()
    # A stored `ingestion` section replaces the defaults wholesale, so one
    # written before `chunking` existed (or a partial one) needs them back.
    defaults = config_service.default_section("ingestion")["chunking"]
    configured = (await config_service.get("ingestion")).get("chunking") or {}
    return TextProcessingPipeline(
        storage_service=await get_storage_factory().get_storage_service(),
        chunking=ChunkingSettings.from_section({**defaults, **configured}),
        embedding_provider=await get_embedding_provider_factory().get(),
        vector_store=await get_vector_store_factory().get(),
    )


async def _queue_tabular_follow_ups(document: Document) -> None:
    await asyncio.to_thread(profile_columns.delay, str(document.id))
    await asyncio.to_thread(index_table_rows.delay, str(document.id), document.org_id)


async def _build_tabular_pipeline() -> TabularProcessingPipeline:
    repositories = get_repository_factory()
    return TabularProcessingPipeline(
        storage_service=await get_storage_factory().get_storage_service(),
        document_repository=await repositories.get_document_repository(),
        tabular_store=await repositories.get_tabular_store(),
        queue_follow_ups=_queue_tabular_follow_ups,
    )


#: File types that need another pipeline than `_build_pipeline`'s text one.
_PIPELINE_BUILDERS: dict[str, Callable[[], Awaitable[BaseProcessingPipeline[Any]]]] = {
    ".xlsx": _build_tabular_pipeline,
    ".csv": _build_tabular_pipeline,
}


async def _process(document_id: UUID) -> None:
    repository = await get_repository_factory().get_document_repository()
    try:
        document = await repository.update_status(document_id, DocumentStatus.PROCESSING)
    except DocumentNotFoundError:
        logger.info("Document %s was deleted while queued, skipping processing", document_id)
        return
    try:
        build_pipeline = _PIPELINE_BUILDERS.get(document.file_type, _build_pipeline)
        pipeline = await build_pipeline()
        await pipeline.run(document)
        await repository.update_status(document_id, DocumentStatus.READY)
    except Exception:
        # Any error, not just `DocumentNotFoundError`: a run that failed halfway
        # may have stored some vectors, and a retry would no longer find the
        # document that says whose they are.
        if not await _is_deleted(repository, document_id):
            raise
        logger.info("Document %s was deleted while being processed", document_id)
        await _discard_vectors(document_id, document.org_id)


async def _index_table_rows(document_id: UUID, org_id: str) -> None:
    repositories = get_repository_factory()
    repository = await repositories.get_document_repository()
    document = await repository.get_by_id(document_id)
    if document is not None and document.status != DocumentStatus.DELETING:
        try:
            indexer = RowIndexer(
                document_repository=repository,
                tabular_store=await repositories.get_tabular_store(),
                embedding_provider=await get_embedding_provider_factory().get(),
                vector_store=await get_vector_store_factory().get(),
            )
            await indexer.index(document)
            if not await _is_deleted(repository, document_id):
                return
        except Exception:
            if not await _is_deleted(repository, document_id):
                raise
    # Also if it was deleted before this run: an earlier one may have been cut
    # off after storing vectors.
    logger.info("Document %s was deleted, its rows are not indexed", document_id)
    await _discard_vectors(document_id, org_id)


async def _is_deleted(repository: IDocumentRepository, document_id: UUID) -> bool:
    document = await repository.get_by_id(document_id)
    return document is None or document.status == DocumentStatus.DELETING


async def _delete_vectors(document_id: UUID, org_id: str) -> None:
    vector_store = await get_vector_store_factory().get()
    await vector_store.delete(document_id, org_id)


async def _discard_vectors(document_id: UUID, org_id: str) -> None:
    """Delete the vectors of a deleted document, via a retried task if that fails now."""
    try:
        await _delete_vectors(document_id, org_id)
    except VectorStoreError:
        logger.warning("Could not delete the vectors of document %s, queueing it", document_id)
        await asyncio.to_thread(delete_document_vectors.delay, str(document_id), org_id)


def _error_reason(exc: BaseException) -> str:
    """Describe `exc` for storage on the document.

    Any other error's message could quote a connection string or the
    document, so only its type is kept; the worker log has the details.
    """
    if isinstance(exc, _SAFE_TO_STORE):
        return str(exc)
    return f"Unexpected error during processing ({type(exc).__name__})"


async def _mark_failed(document_id: UUID, error_reason: str) -> None:
    repository = await get_repository_factory().get_document_repository()
    await repository.update_status(document_id, DocumentStatus.FAILED, error_reason=error_reason)


class ProcessDocumentTask(DeadLetterTask):
    """Marks the document `failed` when its processing fails terminally."""

    def on_failure(
        self,
        exc: BaseException,
        task_id: str,
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
        einfo: Any,
    ) -> None:
        """Dead-letter the task, then record the failure on the document."""
        super().on_failure(exc, task_id, args, kwargs, einfo)
        document_id = args[0] if args else kwargs.get("document_id")
        try:
            run_async(_mark_failed(UUID(document_id), _error_reason(exc)))
        except Exception:
            logger.exception("Could not mark document %s as failed", document_id)


@celery_app.task(
    name="ingestion.process_document",
    base=ProcessDocumentTask,
    # Status lives on the document; nobody reads a task result, and tracking
    # one would open a result-backend subscription per upload in the API.
    ignore_result=True,
    # Retrying can't fix these.
    dont_autoretry_for=(
        UnsupportedFileTypeError,
        InvalidChunkingConfigError,
        VectorDimensionMismatchError,
    ),
    **RETRY_KWARGS,
)
def process_document(document_id: str) -> None:
    """Run the pipeline for the document's type, updating its status throughout."""
    run_async(_process(UUID(document_id)))


@celery_app.task(
    name="ingestion.index_table_rows",
    base=DeadLetterTask,
    ignore_result=True,
    dont_autoretry_for=(VectorDimensionMismatchError,),
    **RETRY_KWARGS,
)
def index_table_rows(document_id: str, org_id: str) -> None:
    """Make the stored rows of a spreadsheet searchable by meaning."""
    run_async(_index_table_rows(UUID(document_id), org_id))


@celery_app.task(
    name="ingestion.delete_document_vectors",
    base=DeadLetterTask,
    ignore_result=True,
    **RETRY_KWARGS,
)
def delete_document_vectors(document_id: str, org_id: str) -> None:
    """Delete the vectors of a document that no longer exists."""
    run_async(_delete_vectors(UUID(document_id), org_id))
