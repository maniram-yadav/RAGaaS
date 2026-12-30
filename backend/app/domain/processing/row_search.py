"""`SerializedRowRetriever` — find rows by meaning (plan §4.2, "RAG-over-serialized-rows")."""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from app.domain.processing.chunking import ChunkKind, chunk_id
from app.domain.processing.column_profile import TabularColumnProfile
from app.domain.processing.column_selection import AnswerMode, ColumnSelection
from app.domain.processing.embedding import IEmbeddingProvider, Vector
from app.domain.processing.errors import (
    EmbeddingProviderError,
    TabularAnswerError,
    VectorStoreError,
)
from app.domain.processing.row_index import MAX_INDEXED_ROWS
from app.domain.processing.tabular_answer import (
    TabularAnswer,
    TabularAnswerer,
    UnresolvedPart,
    table_columns,
)
from app.domain.processing.tabular_store import AggregateFunction, Aggregation, ITabularStore
from app.domain.processing.vector_store import ChunkFilter, IVectorStore

#: The most rows returned by default. There is no cut-off by similarity,
#: because what counts as similar depends on the embedding model.
MAX_SIMILAR_ROWS = 20


class SerializedRowRetriever(TabularAnswerer):
    """Answers descriptive questions with the rows most similar to them.

    The rows are complete, not just the selected columns: a remark alone doesn't
    say which order it is about. Conditions in the question ("in March") are not
    applied as filters; they only influence the similarity.

    `embedding_provider` must be the provider and model the rows were indexed with.
    """

    def __init__(
        self,
        store: ITabularStore,
        embedding_provider: IEmbeddingProvider,
        vector_store: IVectorStore,
        max_rows: int = MAX_SIMILAR_ROWS,
        max_indexed_rows: int = MAX_INDEXED_ROWS,
    ) -> None:
        if max_rows < 1:
            raise ValueError(f"max_rows must be at least 1, got {max_rows}")
        self._store = store
        self._embedding_provider = embedding_provider
        self._vector_store = vector_store
        self._max_rows = max_rows
        self._max_indexed_rows = max_indexed_rows

    async def answer(
        self,
        question: str,
        document_id: UUID,
        org_id: str,
        selection: ColumnSelection,
        profiles: Sequence[TabularColumnProfile],
    ) -> TabularAnswer:
        if selection.mode is not AnswerMode.DESCRIPTIVE:
            raise ValueError("Only descriptive questions can be answered by searching rows")
        columns = tuple(p.column_name for p in table_columns(selection, profiles))
        table_name = selection.table_name

        def _unanswered(reason: str) -> TabularAnswer:
            return TabularAnswer(
                table_name, columns, unresolved=(UnresolvedPart(None, reason),)
            )

        # Checked before the embedding request, which costs money.
        ((count,),) = (
            row.values()
            for row in await self._store.query_rows(
                document_id, org_id, table_name, (), Aggregation(AggregateFunction.COUNT)
            )
        )
        if not count:
            return _unanswered("No rows are stored for this table.")
        if count > self._max_indexed_rows:
            return _unanswered(
                f"The table has {count} rows. Only tables of up to {self._max_indexed_rows} rows "
                "can be searched by meaning."
            )
        try:
            vector = await self._embedding_provider.embed_query(question)
            if not await self._is_indexed(document_id, org_id, vector):
                return _unanswered("The rows of this file can't be searched by meaning yet.")
            scores = await self._search(document_id, org_id, table_name, vector)
        except (EmbeddingProviderError, VectorStoreError) as exc:
            raise TabularAnswerError(f"The rows could not be searched: {exc}") from exc

        rows = await self._store.get_rows(document_id, org_id, table_name, list(scores))
        found = [index for index in scores if index in rows]
        return TabularAnswer(
            table_name=table_name,
            columns=columns,
            row_count=len(found),
            rows=tuple({name: rows[index].get(name) for name in columns} for index in found),
            scores=tuple(scores[index] for index in found),
            source_columns=selection.columns,
        )

    async def _is_indexed(self, document_id: UUID, org_id: str, vector: Vector) -> bool:
        """Whether `RowIndexer` has finished: it stores the first chunk last."""
        first = ChunkFilter(
            org_id=org_id,
            doc_id=document_id,
            chunk_id=chunk_id(document_id, 0),
            kind=ChunkKind.TABLE_ROW,
        )
        return bool(await self._vector_store.search(vector, 1, first))

    async def _search(
        self, document_id: UUID, org_id: str, table_name: str | None, vector: Vector
    ) -> dict[int, float]:
        """Return the scores of the most similar rows by position, best first."""
        filters = ChunkFilter(
            org_id=org_id, doc_id=document_id, kind=ChunkKind.TABLE_ROW, table_name=table_name
        )
        limit = self._max_rows
        while True:
            results = await self._vector_store.search(vector, limit, filters)
            scores: dict[int, float] = {}
            for result in results:
                if result.chunk.row is not None:
                    scores.setdefault(result.chunk.row.index, result.score)
            if len(scores) >= self._max_rows or len(results) < limit:
                return dict(list(scores.items())[: self._max_rows])
            # Several chunks of one long row took up places of other rows.
            limit *= 2
