"""`TabularProcessingPipeline` — store the schema and rows of spreadsheets."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from app.domain.ingestion.entities import Document
from app.domain.ingestion.loaders import RawDocument, TabularTable
from app.domain.ingestion.repository import IDocumentRepository
from app.domain.processing.pipeline import BaseProcessingPipeline
from app.domain.processing.tabular_store import ITabularStore
from app.domain.storage.service import IStorageService

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class TabularContent:
    """What is stored of a spreadsheet: its schema and the tables it describes."""

    schema: dict[str, Any]
    tables: list[TabularTable]


class TabularProcessingPipeline(BaseProcessingPipeline[TabularContent]):
    """ETL for XLSX/CSV: extract the schema and the rows, and store both.

    Stores no chunks: splitting rows like prose would separate values from
    their column names. The rows are made searchable by a follow-up task, see
    `RowIndexer`.
    """

    def __init__(
        self,
        storage_service: IStorageService,
        document_repository: IDocumentRepository,
        tabular_store: ITabularStore,
        queue_follow_ups: Callable[[Document], Awaitable[None]],
    ) -> None:
        """Create the pipeline.

        Args:
            storage_service: Where the uploaded file is read from.
            document_repository: Where the schema is stored.
            tabular_store: Where the rows are stored.
            queue_follow_ups: Starts the separate background steps that describe
                the columns and index the rows. Awaited once the schema and the
                rows they read are stored.
        """
        super().__init__(storage_service)
        self._document_repository = document_repository
        self._tabular_store = tabular_store
        self._queue_follow_ups = queue_follow_ups

    def transform(self, document: Document, raw_document: RawDocument) -> TabularContent:
        """Return the schema and the tables the loader extracted."""
        if raw_document.schema is None or raw_document.tables is None:
            raise ValueError(f"The loader for {document.file_type!r} extracts no schema")
        return TabularContent(raw_document.schema, raw_document.tables)

    async def load(self, document: Document, transformed: TabularContent) -> None:
        """Store the schema and rows, replacing those of an earlier run, and queue the rest.

        Queueing comes last, so that a retry after failing to store the rows
        doesn't pay for describing the columns again.

        Raises:
            app.domain.ingestion.errors.DocumentNotFoundError: if the document
                was deleted meanwhile.
        """
        await self._document_repository.update_schema(
            document.id, document.org_id, transformed.schema
        )
        for table in transformed.tables:
            await self._tabular_store.store_rows(
                document.id, document.org_id, table.name, table.rows()
            )
        logger.info(
            "Document %s: stored the schema and %d rows of %d tables",
            document.id,
            sum(table.row_count for table in transformed.tables),
            len(transformed.tables),
        )
        await self._queue_follow_ups(document)
