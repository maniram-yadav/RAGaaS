"""`BaseProcessingPipeline` — the shared ETL skeleton (STORY-015, plan §4.2/§5).

Template Method: `run()` fixes the extract -> transform -> load order.
`extract()` is shared, since every document is read from storage and parsed by
the `BaseLoader` for its type; `transform()` varies per document type and
`load()` per destination.

A pipeline never touches `Document.status`: the caller owns the lifecycle.
"""

from __future__ import annotations

import io
from abc import ABC, abstractmethod
from typing import Generic, TypeVar

from app.domain.ingestion.entities import Document
from app.domain.ingestion.loaders import LoaderFactory, RawDocument
from app.domain.storage.service import IStorageService

#: What `transform()` produces and `load()` consumes, e.g. `list[DocumentChunk]`.
TransformedT = TypeVar("TransformedT")


class BaseProcessingPipeline(ABC, Generic[TransformedT]):
    """Template Method skeleton turning a stored file into loaded output."""

    def __init__(self, storage_service: IStorageService) -> None:
        self._storage_service = storage_service

    async def run(self, document: Document) -> TransformedT:
        """Process `document` end to end and return what was loaded."""
        raw_document = await self.extract(document)
        transformed = self.transform(document, raw_document)
        await self.load(document, transformed)
        return transformed

    async def extract(self, document: Document) -> RawDocument:
        """Read `document`'s bytes and parse them with its type's loader.

        Raises:
            app.domain.ingestion.errors.UnsupportedFileTypeError: if no loader
                is registered for `document.file_type`.
            app.domain.storage.errors.StorageObjectNotFoundError: if the
                stored file is gone.
        """
        loader = LoaderFactory.get_loader(document.file_type)
        content = await self._storage_service.read(document.storage_uri)
        return loader.load(io.BytesIO(content), filename=document.filename)

    @abstractmethod
    def transform(self, document: Document, raw_document: RawDocument) -> TransformedT:
        """Turn the extracted content into its loadable form (per document type)."""

    @abstractmethod
    async def load(self, document: Document, transformed: TransformedT) -> None:
        """Persist the transformed output (per destination).

        Must be idempotent: a task may run more than once for one document.
        """
