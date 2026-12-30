"""Background work on spreadsheets whose schema is stored.

`profile_columns` is queued by `process_document` and doesn't touch
`Document.status`: a spreadsheet whose columns could not be described is still
`ready`, but has no column profiles. The failed task is then dead-lettered.

Like `ingestion_tasks`, this module resolves interfaces through their factories.
"""

from __future__ import annotations

import logging
from uuid import UUID

from app.core.llm_provider_factory import get_llm_provider_factory
from app.core.repository_factory import get_repository_factory
from app.domain.ingestion.entities import DocumentStatus
from app.domain.ingestion.errors import DocumentNotFoundError
from app.domain.processing.column_profiler import ColumnProfilerService
from app.workers.async_bridge import run_async
from app.workers.celery_app import RETRY_KWARGS, DeadLetterTask, celery_app

logger = logging.getLogger(__name__)


async def _profile(document_id: UUID) -> None:
    repositories = get_repository_factory()
    document = await (await repositories.get_document_repository()).get_by_id(document_id)
    # Checked before calling the LLM, so that no deleted data is sent to it.
    if document is None or document.status == DocumentStatus.DELETING:
        logger.info("Document %s was deleted, skipping column profiling", document_id)
        return
    service = ColumnProfilerService(
        llm_provider=await get_llm_provider_factory().get(),
        profile_repository=await repositories.get_tabular_profile_repository(),
    )
    try:
        await service.profile(document)
    except DocumentNotFoundError:
        logger.info("Document %s was deleted while being profiled", document_id)


@celery_app.task(
    name="tabular.profile_columns",
    base=DeadLetterTask,
    ignore_result=True,
    **RETRY_KWARGS,
)
def profile_columns(document_id: str) -> None:
    """Describe the columns of a spreadsheet and store their profiles."""
    run_async(_profile(UUID(document_id)))
