"""`TextProcessingPipeline` — clean, split, embed and store non-tabular documents."""

from __future__ import annotations

import logging
from collections.abc import Iterator

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.domain.ingestion.entities import Document
from app.domain.ingestion.loaders import RawDocument
from app.domain.processing.chunking import ChunkingSettings, DocumentChunk
from app.domain.processing.cleaning import clean_text
from app.domain.processing.embedding import IEmbeddingProvider
from app.domain.processing.pipeline import BaseProcessingPipeline
from app.domain.processing.vector_store import IVectorStore
from app.domain.storage.service import IStorageService

logger = logging.getLogger(__name__)


class TextProcessingPipeline(BaseProcessingPipeline[list[DocumentChunk]]):
    """ETL for text/PDF/DOCX: clean and split the text, then store embedded chunks."""

    def __init__(
        self,
        storage_service: IStorageService,
        chunking: ChunkingSettings,
        embedding_provider: IEmbeddingProvider,
        vector_store: IVectorStore,
    ) -> None:
        super().__init__(storage_service)
        self._chunking = chunking
        self._embedding_provider = embedding_provider
        self._vector_store = vector_store

    def transform(self, document: Document, raw_document: RawDocument) -> list[DocumentChunk]:
        """Clean and split the text, using the chunk size for the document's type.

        Pages are split independently, so a chunk always belongs to exactly
        one page and can be cited (there is no overlap across a page break).
        """
        config = self._chunking.for_file_type(document.file_type)
        splitter = RecursiveCharacterTextSplitter(
            chunk_size=config.chunk_size, chunk_overlap=config.chunk_overlap
        )
        pieces = (
            (page, piece)
            for page, text in _pages(raw_document)
            for piece in splitter.split_text(clean_text(text))
        )
        return [
            DocumentChunk(
                document_id=document.id,
                org_id=document.org_id,
                index=index,
                content=piece,
                source=document.filename,
                page=page,
            )
            for index, (page, piece) in enumerate(pieces)
        ]

    async def load(self, document: Document, transformed: list[DocumentChunk]) -> None:
        """Embed the chunks and make them the document's only stored vectors.

        Raises:
            app.domain.processing.errors.EmbeddingProviderError: if embedding
                fails; previously stored vectors are then left untouched.
            app.domain.processing.errors.VectorStoreError: if storing fails.
        """
        vectors = (
            await self._embedding_provider.embed_documents([chunk.content for chunk in transformed])
            if transformed
            else []
        )
        # Upserting only overwrites matching chunk ids, so without this the
        # extra chunks of a longer earlier version would stay searchable.
        await self._vector_store.delete(document.id, document.org_id)
        if not transformed:
            logger.warning("Document %s contains no extractable text", document.id)
            return
        await self._vector_store.upsert(transformed, vectors)
        logger.info("Document %s stored as %d embedded chunks", document.id, len(transformed))


def _pages(raw_document: RawDocument) -> Iterator[tuple[int | None, str]]:
    """Yield `(page number, text)`; unpaginated content is one page-less block.

    Slices by the per-page `char_count` that `PdfLoader` records instead of
    splitting on its `\\f` separator, which a page's own text may contain.
    """
    pages = raw_document.metadata.get("pages")
    if not pages:
        yield None, raw_document.content
        return
    start = 0
    for page in pages:
        end = start + page["char_count"]
        yield page["page"], raw_document.content[start:end]
        start = end + 1  # skip the separator
