"""`/api/documents/*` router (STORY-010).

Multipart upload plus the basic CRUD surface from plan §7
(`POST /upload`, `GET`, `GET /{id}`, `DELETE /{id}`). Depends only on
`IStorageService`/`IDocumentRepository`/`IVectorStore` (resolved via
`StorageFactory`/`RepositoryFactory`/`VectorStoreFactory`) and `ConfigService`
— never a concrete implementation (Dependency Inversion).

A successful upload is answered while the `Document` is still
`DocumentStatus.UPLOADED`; parsing/chunking its content happens in the
background `process_document` Celery task enqueued here (STORY-015), so
clients poll `GET /{id}` to follow the status.

Multi-tenancy: every query is scoped by the caller's `org_id`. `list_by_org`
filters at the query level; `get`/`delete` 404 (never leak existence) for a
document belonging to a different org. The org/tenant model itself hasn't
been built yet (`User.org_id` is a nullable placeholder — see STORY-006's
"Out of scope"), so a user with no `org_id` is scoped to their own user id
instead, keeping isolation meaningful without a real `Organization` model.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from app.api.deps import get_current_user, org_id_for
from app.api.quotas import (
    QuotaExceededResponse,
    get_quota_service,
    quota_check_failed,
    quota_exceeded,
)
from app.core.config import ConfigService, get_config_service
from app.core.repository_factory import RepositoryFactory, get_repository_factory
from app.core.storage_factory import StorageFactory, get_storage_factory
from app.core.vector_store_factory import VectorStoreFactory, get_vector_store_factory
from app.domain.billing import QuotaCheckError, QuotaExceededError, QuotaService
from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.ingestion.errors import (
    DocumentNotFoundError,
    FileTooLargeError,
    UnsupportedFileTypeError,
)
from app.domain.ingestion.repository import IDocumentRepository
from app.domain.ingestion.upload_validation import validate_upload
from app.domain.processing import IVectorStore, VectorStoreError
from app.domain.storage.errors import StorageObjectNotFoundError
from app.domain.storage.service import IStorageService
from app.domain.users.entities import User
from app.workers import ingestion_tasks

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/documents", tags=["documents"])

#: Fallback values used only if `system_config.ingestion` (STORY-003's
#: registered default builder) is somehow unavailable — normal operation
#: always resolves these through `ConfigService`.
_FALLBACK_MAX_UPLOAD_SIZE_BYTES = 20 * 1024 * 1024
_FALLBACK_ALLOWED_EXTENSIONS = [".txt", ".pdf", ".docx", ".xlsx", ".csv"]


class DocumentResponse(BaseModel):
    """Public projection of a `Document`."""

    id: UUID
    org_id: str
    filename: str
    file_type: str
    status: str
    #: Serialized as `schema_json`; the attribute is named differently because
    #: `BaseModel.schema_json` is an existing (deprecated) pydantic method.
    document_schema: dict[str, Any] | None = Field(serialization_alias="schema_json")
    uploaded_by: UUID
    created_at: datetime

    @classmethod
    def from_domain(cls, document: Document) -> DocumentResponse:
        return cls(
            id=document.id,
            org_id=document.org_id,
            filename=document.filename,
            file_type=document.file_type,
            status=DocumentStatus(document.status).value,
            document_schema=document.schema_json,
            uploaded_by=document.uploaded_by,
            created_at=document.created_at,
        )


async def get_document_repository(
    repository_factory: RepositoryFactory = Depends(get_repository_factory),
) -> IDocumentRepository:
    """Resolve the active `IDocumentRepository` (mirrors `get_auth_service`'s shape)."""
    return await repository_factory.get_document_repository()


async def get_storage_service(
    storage_factory: StorageFactory = Depends(get_storage_factory),
) -> IStorageService:
    """Resolve the active `IStorageService`."""
    return await storage_factory.get_storage_service()


async def get_vector_store(
    vector_store_factory: VectorStoreFactory = Depends(get_vector_store_factory),
) -> IVectorStore:
    """Resolve the active `IVectorStore`."""
    return await vector_store_factory.get()


def get_document_processing_enqueuer() -> Callable[[str], Any]:
    """The callable that queues a document id for background processing.

    A dependency so tests can substitute a recorder and never need a broker.
    """
    return ingestion_tasks.process_document.delay


async def _read_capped(file: UploadFile, cap: int) -> bytes:
    """Read at most `cap + 1` bytes from `file`.

    Lets an oversized upload be rejected without buffering an arbitrarily
    large file in memory first — reading stops as soon as more than `cap`
    bytes have been seen, which is enough for `validate_upload` to raise
    `FileTooLargeError`.
    """
    chunks: list[bytes] = []
    total = 0
    while total <= cap:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks)


async def _discard_file(storage_service: IStorageService, storage_uri: str) -> None:
    try:
        await storage_service.delete(storage_uri)
    except Exception:
        logger.exception("Could not delete the file of a refused upload: %s", storage_uri)


@router.post(
    "/upload",
    response_model=DocumentResponse,
    status_code=status.HTTP_201_CREATED,
    responses={status.HTTP_402_PAYMENT_REQUIRED: {"model": QuotaExceededResponse}},
)
async def upload_document(
    file: UploadFile = File(...),
    current_user: User = Depends(get_current_user),
    document_repository: IDocumentRepository = Depends(get_document_repository),
    storage_service: IStorageService = Depends(get_storage_service),
    config_service: ConfigService = Depends(get_config_service),
    enqueue_processing: Callable[[str], Any] = Depends(get_document_processing_enqueuer),
    quotas: QuotaService = Depends(get_quota_service),
) -> DocumentResponse | JSONResponse:
    """Validate, store, and record an uploaded file, then queue its processing.

    Rejects an oversized or disallowed file type, and any file if the plan's
    document limit is reached (402), before anything is persisted. If the
    broker is unreachable the upload itself still stands, but the document is
    marked `DocumentStatus.FAILED` rather than left waiting for a task that was
    never queued.
    """
    ingestion_section = await config_service.get("ingestion")
    max_size_bytes = int(
        ingestion_section.get("max_upload_size_bytes", _FALLBACK_MAX_UPLOAD_SIZE_BYTES)
    )
    allowed_extensions = ingestion_section.get(
        "allowed_extensions", _FALLBACK_ALLOWED_EXTENSIONS
    )

    filename = file.filename or ""
    content = await _read_capped(file, max_size_bytes)

    try:
        extension = validate_upload(
            filename=filename,
            content=content,
            allowed_extensions=allowed_extensions,
            max_size_bytes=max_size_bytes,
        )
    except UnsupportedFileTypeError as exc:
        raise HTTPException(
            status_code=status.HTTP_415_UNSUPPORTED_MEDIA_TYPE, detail=str(exc)
        ) from exc
    except FileTooLargeError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail=str(exc)
        ) from exc

    org_id = org_id_for(current_user)
    try:
        await quotas.check_documents(org_id)
    except QuotaExceededError as exc:
        return quota_exceeded(exc)
    except QuotaCheckError as exc:
        raise quota_check_failed(exc) from exc

    storage_uri = await storage_service.save(filename, content)

    document = Document(
        org_id=org_id,
        filename=filename,
        file_type=extension,
        storage_uri=storage_uri,
        uploaded_by=current_user.id,
    )
    try:
        # Checked again, because other uploads may have finished since.
        async with quotas.document_slot(org_id):
            created = await document_repository.create(document)
    except QuotaExceededError as exc:
        await _discard_file(storage_service, storage_uri)
        return quota_exceeded(exc)
    except QuotaCheckError as exc:
        await _discard_file(storage_service, storage_uri)
        raise quota_check_failed(exc) from exc
    try:
        # Publishing is blocking network I/O, so keep it off the event loop.
        await asyncio.to_thread(enqueue_processing, str(created.id))
    except Exception:
        logger.exception("Could not enqueue processing of document %s", created.id)
        created = await document_repository.update_status(
            created.id,
            DocumentStatus.FAILED,
            error_reason="The document could not be queued for processing",
        )
    return DocumentResponse.from_domain(created)


@router.get("", response_model=list[DocumentResponse])
async def list_documents(
    current_user: User = Depends(get_current_user),
    document_repository: IDocumentRepository = Depends(get_document_repository),
) -> list[DocumentResponse]:
    """List every document belonging to the caller's org."""
    documents = await document_repository.list_by_org(org_id_for(current_user))
    return [DocumentResponse.from_domain(document) for document in documents]


@router.get("/{document_id}", response_model=DocumentResponse)
async def get_document(
    document_id: UUID,
    current_user: User = Depends(get_current_user),
    document_repository: IDocumentRepository = Depends(get_document_repository),
) -> DocumentResponse:
    """Fetch one document, 404ing (never leaking existence) for another org's document."""
    document = await document_repository.get_by_id(document_id)
    if document is None or document.org_id != org_id_for(current_user):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")
    return DocumentResponse.from_domain(document)


@router.delete("/{document_id}", status_code=status.HTTP_204_NO_CONTENT, response_model=None)
async def delete_document(
    document_id: UUID,
    current_user: User = Depends(get_current_user),
    document_repository: IDocumentRepository = Depends(get_document_repository),
    storage_service: IStorageService = Depends(get_storage_service),
    vector_store: IVectorStore = Depends(get_vector_store),
) -> None:
    """Delete a document's vectors, its stored file and its metadata.

    404s (never leaking existence) for another org's document.

    The order matters. `DocumentStatus.DELETING` comes first: from then on a
    worker still processing the document can't finish it and removes whatever
    it stored. The row goes last, so if any step fails the document is still
    listed and the same request can be repeated.
    """
    document = await document_repository.get_by_id(document_id)
    if document is None or document.org_id != org_id_for(current_user):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Document not found")

    try:
        await document_repository.update_status(document_id, DocumentStatus.DELETING)
    except DocumentNotFoundError as exc:  # A concurrent request deleted it first.
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Document not found"
        ) from exc

    try:
        await vector_store.delete(document.id, document.org_id)
    except VectorStoreError as exc:
        logger.exception("Could not delete the vectors of document %s", document_id)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The document could not be deleted. Please try again.",
        ) from exc

    try:
        await storage_service.delete(document.storage_uri)
    except StorageObjectNotFoundError:
        pass  # Already gone from storage; still remove the metadata row below.

    try:
        await document_repository.delete(document_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Document not found"
        ) from exc
