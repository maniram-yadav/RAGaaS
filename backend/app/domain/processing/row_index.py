"""`RowIndexer` — make the rows of a spreadsheet searchable by meaning (plan §4.2).

Every row becomes a text that names its table and columns, which is embedded
and stored like a passage of a document. `SerializedRowRetriever` searches them.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Mapping
from typing import Any

from langchain_text_splitters import RecursiveCharacterTextSplitter

from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.ingestion.errors import DocumentNotFoundError
from app.domain.ingestion.repository import IDocumentRepository
from app.domain.processing.chunking import DocumentChunk, TableRowRef
from app.domain.processing.cleaning import clean_text
from app.domain.processing.embedding import IEmbeddingProvider
from app.domain.processing.tabular_store import ITabularStore
from app.domain.processing.vector_store import IVectorStore

logger = logging.getLogger(__name__)

#: Tables with more rows are not indexed: every row costs an embedding and
#: several KB of vector storage, and a table is loaded into memory as a whole.
MAX_INDEXED_ROWS = 50_000

#: Characters per chunk. Embedding providers batch by number of texts, so much
#: longer ones could exceed what a single request may hold.
MAX_CHUNK_LENGTH = 1_000

#: Chunks embedded and stored at a time, which bounds the vectors in memory.
BATCH_SIZE = 256

#: Longer table and column names are cut, so that they leave room for the cells.
_MAX_NAME_LENGTH = 100

_OVERLAP = 100


class RowIndexer:
    """Embeds and stores the rows of a spreadsheet, replacing its earlier vectors.

    The document's first chunk is stored last. `SerializedRowRetriever` takes its
    presence as proof that the index is complete, so that a search while indexing
    is running, or after it failed, doesn't pass off some of the rows as all.
    """

    def __init__(
        self,
        document_repository: IDocumentRepository,
        tabular_store: ITabularStore,
        embedding_provider: IEmbeddingProvider,
        vector_store: IVectorStore,
        max_rows: int = MAX_INDEXED_ROWS,
    ) -> None:
        self._document_repository = document_repository
        self._tabular_store = tabular_store
        self._embedding_provider = embedding_provider
        self._vector_store = vector_store
        self._max_rows = max_rows

    async def index(self, document: Document) -> None:
        """Index every table of `document` that isn't too large. Repeating it is safe.

        Raises:
            ValueError: if the document has no schema, so it isn't a processed
                spreadsheet.
            app.domain.ingestion.errors.DocumentNotFoundError: if the document
                is deleted meanwhile. The caller must then remove its vectors.
            app.domain.processing.errors.EmbeddingProviderError: if embedding fails.
            app.domain.processing.errors.VectorStoreError: if storing fails.
        """
        if document.schema_json is None:
            raise ValueError(f"Document {document.id} has no schema")
        await self._vector_store.delete(document.id, document.org_id)

        first: DocumentChunk | None = None
        batch: list[DocumentChunk] = []
        count = 0
        async for chunk in self._chunks(document, document.schema_json):
            count += 1
            if first is None:
                first = chunk
                continue
            batch.append(chunk)
            if len(batch) == BATCH_SIZE:
                await self._store(document, batch)
                batch = []
        if first is not None:
            if batch:
                await self._store(document, batch)
            await self._store(document, [first])
        logger.info("Document %s: indexed its rows as %d chunks", document.id, count)

    async def _chunks(
        self, document: Document, schema: Mapping[str, Any]
    ) -> AsyncIterator[DocumentChunk]:
        index = 0
        for table in schema["tables"]:
            name, row_count = table["name"], table["row_count"]
            if row_count > self._max_rows:
                logger.warning(
                    "Document %s: a table of %d rows is too large to index", document.id, row_count
                )
                continue
            rows = await self._tabular_store.query_rows(document.id, document.org_id, name)
            for row_index, row in enumerate(rows):
                for text in serialize_row(name or document.filename, row):
                    yield DocumentChunk(
                        document_id=document.id,
                        org_id=document.org_id,
                        index=index,
                        content=text,
                        source=document.filename,
                        row=TableRowRef(name, row_index),
                    )
                    index += 1

    async def _store(self, document: Document, chunks: list[DocumentChunk]) -> None:
        # Indexing can take minutes. Don't keep sending a deleted document's
        # rows to the embedding provider.
        current = await self._document_repository.get_by_id(document.id)
        if current is None or current.status is DocumentStatus.DELETING:
            raise DocumentNotFoundError(document.id)
        vectors = await self._embedding_provider.embed_documents([c.content for c in chunks])
        await self._vector_store.upsert(chunks, vectors)


def serialize_row(table_title: str, row: Mapping[str, Any]) -> list[str]:
    """Return the row as text: the table's name, then one `column: value` per line.

    Blank cells are left out, and a row without any value gives no text. A row
    too long for one chunk gives several. Each names the table, and each part of
    a long cell its column.
    """
    header = f"Table: {_shorten(table_title)}"
    lines: list[str] = []
    for column, cell in row.items():
        value = _to_text(cell)
        if value:
            label = f"{_shorten(column)}: "
            room = MAX_CHUNK_LENGTH - len(header) - 1 - len(label)
            lines += [label + part for part in _split(value, room)]

    chunks: list[str] = []
    for line in lines:
        if chunks and len(chunks[-1]) + 1 + len(line) <= MAX_CHUNK_LENGTH:
            chunks[-1] += f"\n{line}"
        else:
            chunks.append(f"{header}\n{line}")
    return chunks


def _to_text(cell: Any) -> str:
    if cell is None:
        return ""
    if isinstance(cell, bool):
        return "true" if cell else "false"
    return " ".join(clean_text(cell).split()) if isinstance(cell, str) else str(cell)


def _split(text: str, max_length: int) -> list[str]:
    if len(text) <= max_length:
        return [text]
    # The overlap keeps a phrase whole that a cut would otherwise go through.
    return RecursiveCharacterTextSplitter(
        chunk_size=max_length, chunk_overlap=_OVERLAP
    ).split_text(text)


def _shorten(name: str) -> str:
    name = " ".join(name.split())
    return name if len(name) <= _MAX_NAME_LENGTH else f"{name[: _MAX_NAME_LENGTH - 3]}..."
