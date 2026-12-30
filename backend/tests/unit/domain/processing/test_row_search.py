"""Unit tests for indexing and searching spreadsheet rows (STORY-032).

The embeddings are fakes that compare words, so these prove how rows are
indexed, searched and returned, not how well a real model understands them.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.ingestion.errors import DocumentNotFoundError
from app.domain.processing import (
    AnswerMode,
    ChunkFilter,
    ColumnSelection,
    DocumentChunk,
    EmbeddingProviderError,
    IEmbeddingProvider,
    RowIndexer,
    SerializedRowRetriever,
    TabularAnswer,
    TabularAnswerError,
    TabularColumnProfile,
    Vector,
    VectorStoreError,
)
from app.domain.processing.row_index import BATCH_SIZE, MAX_CHUNK_LENGTH, serialize_row
from app.domain.retrieval import SemanticRetriever
from tests.fakes import (
    InMemoryDocumentRepository,
    InMemoryTabularStore,
    InMemoryVectorStore,
    WordEmbeddingProvider,
)

ORG = "org-1"
QUESTION = "Which rows mention late delivery?"
ORDERS = [
    {"order": 1, "city": "Pune", "note": "Everything was perfect"},
    {"order": 2, "city": "Delhi", "note": "Complained about late delivery"},
    {"order": 3, "city": None, "note": None},
    {"order": 4, "city": "Pune", "note": "Wrong colour, asked for a refund"},
    {"order": 5, "city": "Agra", "note": "Delivery was two weeks late"},
]


class _Orders:
    """A spreadsheet whose rows are stored but not indexed yet."""

    def __init__(self, tables: dict[str | None, list[dict[str, Any]]], org_id: str = ORG) -> None:
        self.tables = tables
        self.documents = InMemoryDocumentRepository()
        self.store = InMemoryTabularStore(self.documents)
        self.vectors = InMemoryVectorStore()
        self.embedder = AsyncMock(spec=IEmbeddingProvider, wraps=WordEmbeddingProvider())
        self.document = Document(
            org_id=org_id,
            filename="orders.xlsx",
            file_type=".xlsx",
            storage_uri="file:///orders.xlsx",
            uploaded_by=uuid4(),
            schema_json={
                "tables": [{"name": name, "row_count": len(rows)} for name, rows in tables.items()]
            },
        )
        self.profiles = [
            TabularColumnProfile(self.document.id, name, column, "string", "", [])
            for name, rows in tables.items()
            for column in rows[0]
        ]

    async def save(self) -> None:
        await self.documents.create(self.document)
        for name, rows in self.tables.items():
            await self.store.store_rows(self.document.id, self.document.org_id, name, rows)

    async def index(self, **options: Any) -> None:
        indexer = RowIndexer(self.documents, self.store, self.embedder, self.vectors, **options)
        await indexer.index(self.document)

    async def ask(
        self,
        question: str = QUESTION,
        table: str | None = None,
        org_id: str = ORG,
        mode: AnswerMode = AnswerMode.DESCRIPTIVE,
        columns: tuple[str, ...] = ("note",),
        **options: Any,
    ) -> TabularAnswer:
        retriever = SerializedRowRetriever(self.store, self.embedder, self.vectors, **options)
        selection = ColumnSelection(table, columns, mode, None, 0.9)
        return await retriever.answer(
            question, self.document.id, org_id, selection, self.profiles
        )


async def _indexed(tables: dict[str | None, list[dict[str, Any]]]) -> _Orders:
    orders = _Orders(tables)
    await orders.save()
    await orders.index()
    return orders


def _reason(answer: TabularAnswer) -> str:
    assert not answer.is_answered
    (part,) = answer.unresolved
    return part.reason


# --- Searching ----------------------------------------------------------------


async def test_a_descriptive_question_finds_the_relevant_rows_first() -> None:
    """The acceptance criterion."""
    orders = await _indexed({None: ORDERS})

    answer = await orders.ask(max_rows=2)

    assert answer.is_answered
    assert {row["order"] for row in answer.rows} == {2, 5}
    assert answer.row_count == 2
    assert len(answer.scores) == 2
    assert answer.scores[0] >= answer.scores[1] > 0
    # Whole rows, in the order of the table, not just the selected column.
    assert answer.columns == ("order", "city", "note")
    assert all(tuple(row) == answer.columns for row in answer.rows)
    assert (answer.aggregation, answer.value, answer.filters) == (None, None, ())


async def test_the_source_columns_are_the_selected_ones() -> None:
    """STORY-033A: the rows are complete, but the answer comes from what was selected."""
    orders = await _indexed({None: ORDERS})

    answer = await orders.ask(columns=("city", "note"))

    assert answer.source_columns == ("city", "note")
    assert answer.columns == ("order", "city", "note")


async def test_only_the_selected_sheet_is_searched() -> None:
    other = [{"order": 9, "note": "late delivery late delivery"}]
    orders = await _indexed({"Orders": ORDERS, "Archive": other})

    assert {row["order"] for row in (await orders.ask(table="Orders")).rows} == {1, 2, 3, 4, 5}
    assert [row["order"] for row in (await orders.ask(table="Archive")).rows] == [9]


async def test_a_long_row_is_found_once_and_takes_no_place_of_another() -> None:
    long_row = {"order": 1, "note": "late delivery " * 1000}
    orders = await _indexed({None: [long_row, {"order": 2, "note": "late"}]})
    assert len(orders.vectors.stored) > 5

    answer = await orders.ask(max_rows=2)

    assert [row["order"] for row in answer.rows] == [1, 2]
    assert answer.rows[0] == long_row


async def test_another_org_finds_nothing() -> None:
    orders = await _indexed({None: ORDERS})
    orders.embedder.reset_mock()

    assert "No rows are stored" in _reason(await orders.ask(org_id="org-2"))
    orders.embedder.embed_query.assert_not_awaited()


async def test_rows_that_are_not_indexed_are_reported() -> None:
    orders = _Orders({None: ORDERS})
    await orders.save()

    assert "can't be searched by meaning yet" in _reason(await orders.ask())


async def test_a_partial_index_is_not_searched() -> None:
    rows = [{"order": n, "note": f"late delivery {n}"} for n in range(BATCH_SIZE * 2)]
    orders = _Orders({None: rows})
    await orders.save()
    embed = orders.embedder.embed_documents
    embed.side_effect = [[[1.0] * 4096] * BATCH_SIZE, EmbeddingProviderError("status=429")]

    with pytest.raises(EmbeddingProviderError):
        await orders.index()

    assert len(orders.vectors.stored) == BATCH_SIZE
    assert "can't be searched by meaning yet" in _reason(await orders.ask())

    embed.side_effect = None
    await orders.index()
    assert (await orders.ask()).is_answered


async def test_a_table_too_large_to_index_is_reported_and_costs_nothing() -> None:
    orders = _Orders({"Big": ORDERS, "Small": ORDERS[:2]})
    await orders.save()

    await orders.index(max_rows=4)

    assert {chunk.row and chunk.row.table_name for chunk, _ in orders.vectors.stored.values()} == {
        "Small"
    }
    reason = _reason(await orders.ask(table="Big", max_indexed_rows=4))
    assert "has 5 rows" in reason and "up to 4" in reason
    orders.embedder.embed_query.assert_not_awaited()
    assert (await orders.ask(table="Small", max_indexed_rows=4)).is_answered


@pytest.mark.parametrize("failing", ["embed", "search"])
async def test_an_outage_is_a_tabular_answer_error(
    failing: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    orders = await _indexed({None: ORDERS})
    if failing == "embed":
        orders.embedder.embed_query.side_effect = EmbeddingProviderError("status=500")
    else:
        search = AsyncMock(side_effect=VectorStoreError("status=500"))
        monkeypatch.setattr(orders.vectors, "search", search)

    with pytest.raises(TabularAnswerError, match="status=500"):
        await orders.ask()


async def test_unsuitable_selections_are_refused() -> None:
    orders = await _indexed({None: ORDERS})

    with pytest.raises(ValueError, match="descriptive"):
        await orders.ask(mode=AnswerMode.ANALYTICAL)
    with pytest.raises(ValueError, match="not in the profiles"):
        await orders.ask(table="Unknown")
    with pytest.raises(ValueError, match="not in the profiles"):
        await orders.ask(columns=("unknown",))
    with pytest.raises(ValueError, match="max_rows"):
        await orders.ask(max_rows=0)


def test_every_row_has_a_score_or_none_has() -> None:
    with pytest.raises(ValueError, match="score"):
        TabularAnswer(None, ("a",), row_count=2, rows=({"a": 1}, {"a": 2}), scores=(0.5,))


async def test_the_chat_retriever_does_not_see_rows() -> None:
    """Chat answers from passages; rows must not crowd them out before STORY-033."""
    orders = await _indexed({None: ORDERS})
    passage = DocumentChunk(uuid4(), ORG, 0, "Our terms of delivery", "terms.pdf", page=1)
    embedder = WordEmbeddingProvider()
    await orders.vectors.upsert([passage], await embedder.embed_documents([passage.content]))

    found = await SemanticRetriever(embedder, orders.vectors).retrieve(
        QUESTION, 10, ChunkFilter(org_id=ORG)
    )

    assert [chunk.source for chunk in found] == ["terms.pdf"]


# --- Indexing -----------------------------------------------------------------


async def test_chunks_carry_their_row_and_tenant() -> None:
    orders = await _indexed({"Orders": ORDERS[:1], "Costs": [{"item": "Fuel"}, {"item": "Rent"}]})

    chunks = orders.vectors.chunks_of(orders.document.id)

    assert [(c.index, c.row and (c.row.table_name, c.row.index)) for c in chunks] == [
        (0, ("Orders", 0)),
        (1, ("Costs", 0)),
        (2, ("Costs", 1)),
    ]
    assert {(c.org_id, c.source, c.page) for c in chunks} == {(ORG, "orders.xlsx", None)}
    assert chunks[1].content == "Table: Costs\nitem: Fuel"


async def test_indexing_again_leaves_no_stale_rows() -> None:
    orders = await _indexed({None: ORDERS})
    orders.document.schema_json = {"tables": [{"name": None, "row_count": 1}]}
    await orders.store.store_rows(orders.document.id, ORG, None, [{"note": "new"}])

    await orders.index()

    (chunk,) = orders.vectors.chunks_of(orders.document.id)
    assert chunk.content == "Table: orders.xlsx\nnote: new"


async def test_vectors_are_made_and_stored_in_batches_with_the_first_row_last() -> None:
    rows = [{"n": n} for n in range(BATCH_SIZE * 2 + 10)]
    orders = _Orders({None: rows})
    await orders.save()
    batches: list[list[int]] = []

    async def _upsert(chunks: list[DocumentChunk], vectors: list[Vector]) -> None:
        batches.append([chunk.index for chunk in chunks])

    orders.vectors.upsert = _upsert  # type: ignore[method-assign]

    await orders.index()

    assert [len(batch) for batch in batches] == [BATCH_SIZE, BATCH_SIZE, 9, 1]
    assert batches[-1] == [0]
    assert sorted(index for batch in batches for index in batch) == list(range(len(rows)))


async def test_nothing_more_is_sent_once_the_document_is_deleted() -> None:
    rows = [{"n": n} for n in range(BATCH_SIZE * 3)]
    orders = _Orders({None: rows})
    await orders.save()

    async def _embed(texts: list[str]) -> list[Vector]:
        await orders.documents.update_status(orders.document.id, DocumentStatus.DELETING)
        return await WordEmbeddingProvider().embed_documents(texts)

    orders.embedder.embed_documents.side_effect = _embed

    with pytest.raises(DocumentNotFoundError):
        await orders.index()

    orders.embedder.embed_documents.assert_awaited_once()


async def test_a_document_without_a_schema_is_refused() -> None:
    orders = _Orders({None: ORDERS})
    orders.document.schema_json = None

    with pytest.raises(ValueError, match="no schema"):
        await orders.index()


# --- Serializing --------------------------------------------------------------


def test_a_row_names_its_table_and_columns_and_leaves_out_blanks() -> None:
    row = {"id": 7, "paid": True, "note": "two\n lines ", "x": None, "price": 1.5, "zero": 0}

    assert serialize_row("Orders", row) == [
        "Table: Orders\nid: 7\npaid: true\nnote: two lines\nprice: 1.5\nzero: 0"
    ]


def test_an_empty_row_has_no_text() -> None:
    assert serialize_row("Orders", {"a": None, "b": "  "}) == []


def test_a_long_row_is_split_without_losing_text_or_context() -> None:
    words = [f"word{n}" for n in range(1000)]
    row = {"id": 1, "note": " ".join(words), "c" * 5000: "last"}

    texts = serialize_row("T" * 5000, row)

    assert len(texts) > 5
    assert all(len(text) <= MAX_CHUNK_LENGTH for text in texts)
    assert all(text.startswith("Table: TTT") for text in texts)
    for text in texts:
        assert all(": " in line for line in text.split("\n"))
    found = " ".join(texts).split()
    assert set(words) <= set(found)
    assert "last" in found
