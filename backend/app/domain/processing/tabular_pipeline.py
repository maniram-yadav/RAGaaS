"""`TabularProcessingPipeline` — store the schema of spreadsheets (STORY-026)."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any

from app.domain.ingestion.entities import Document
from app.domain.ingestion.loaders import RawDocument
from app.domain.ingestion.repository import IDocumentRepository
from app.domain.processing.pipeline import BaseProcessingPipeline
from app.domain.storage.service import IStorageService

logger = logging.getLogger(__name__)


class TabularProcessingPipeline(BaseProcessingPipeline[dict[str, Any]]):
    """ETL for XLSX/CSV: extract the schema and store it on the document.

    Stores no chunks: splitting rows like prose would separate values from
    their column names. Storing and searching rows is a later step (plan §4.2).
    """

    def __init__(
        self,
        storage_service: IStorageService,
        document_repository: IDocumentRepository,
        queue_profiling: Callable[[Document], Awaitable[None]],
    ) -> None:
        """Create the pipeline.

        Args:
            storage_service: Where the uploaded file is read from.
            document_repository: Where the schema is stored.
            queue_profiling: Starts the separate background step that describes
                the columns. Awaited once the schema it reads is stored.
        """
        super().__init__(storage_service)
        self._document_repository = document_repository
        self._queue_profiling = queue_profiling

    def transform(self, document: Document, raw_document: RawDocument) -> dict[str, Any]:
        """Return the schema the loader extracted."""
        if raw_document.schema is None:
            raise ValueError(f"The loader for {document.file_type!r} extracts no schema")
        return raw_document.schema

    async def load(self, document: Document, transformed: dict[str, Any]) -> None:
        """Store the schema, replacing that of an earlier run, and queue its profiling.

        Raises:
            app.domain.ingestion.errors.DocumentNotFoundError: if the document
                was deleted meanwhile.
        """
        await self._document_repository.update_schema(document.id, document.org_id, transformed)
        logger.info(
            "Document %s: stored the schema of %d tables", document.id, len(transformed["tables"])
        )
        await self._queue_profiling(document)
