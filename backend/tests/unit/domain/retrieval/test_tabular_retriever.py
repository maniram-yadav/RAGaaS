"""Unit tests for `TabularRetriever` and `TabularFirstRetriever` (STORY-033)."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.domain.generation import LLMProviderError
from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.processing import (
    AggregateFunction,
    Aggregation,
    AnswerMode,
    ChunkFilter,
    ChunkKind,
    ColumnSelection,
    ColumnSelectionError,
    ColumnSelectionStrategy,
    EmbeddingMatchColumnSelector,
    EmbeddingProviderError,
    TabularAnswer,
    TabularAnswerer,
    TabularAnswerError,
    TabularColumnProfile,
    UnresolvedPart,
    VectorStoreError,
)
from app.domain.processing.filter_extraction import FilterExtractor
from app.domain.processing.row_lookup import RowLookupAnswerer
from app.domain.retrieval import (
    IRetriever,
    RetrievedChunk,
    TableResult,
    TabularFirstRetriever,
    TabularRetriever,
)
from tests.fakes import ConditionReadingLLM, InMemoryRepositories, WordEmbeddingProvider

ORG = "org-1"
ROWS = ChunkFilter(org_id=ORG, kind=ChunkKind.TABLE_ROW)
TOTAL = TabularAnswer(
    None,
    ("Revenue",),
    row_count=2,
    aggregation=Aggregation(AggregateFunction.SUM, "Revenue"),
    value=30.5,
)
PASSAGE = RetrievedChunk(uuid4(), uuid4(), "Revenue grew.", "report.pdf", 3, 0.9)


class _Selector(ColumnSelectionStrategy):
    """Returns `pick`, and records what it was shown."""

    def __init__(self, pick: ColumnSelection | Exception | None) -> None:
        self.pick = pick
        self.shown: list[TabularColumnProfile] = []

    async def select(
        self, question: str, profiles: Sequence[TabularColumnProfile]
    ) -> ColumnSelection | None:
        self.shown = list(profiles)
        if isinstance(self.pick, Exception):
            raise self.pick
        return self.pick


def _pick(
    label: str, mode: AnswerMode = AnswerMode.ANALYTICAL, confidence: float = 0.9
) -> ColumnSelection:
    aggregation = TOTAL.aggregation if mode is AnswerMode.ANALYTICAL else None
    return ColumnSelection(label, ("Revenue",), mode, aggregation, confidence)


async def _add(
    repositories: InMemoryRepositories,
    filename: str,
    tables: dict[str | None, list[dict[str, Any]]] | None = None,
    org_id: str = ORG,
    status: DocumentStatus = DocumentStatus.READY,
    age: int = 0,
) -> Document:
    """Store a spreadsheet; by default with one unnamed table of two rows."""
    tables = tables or {None: [{"Revenue": 10.5}, {"Revenue": 20.0}]}
    schema = {
        "tables": [
            {
                "name": name,
                "columns": [
                    {"name": column, "dtype": "float", "sample_values": []} for column in rows[0]
                ],
            }
            for name, rows in tables.items()
        ]
    }
    document = await repositories.documents.create(
        Document(
            org_id=org_id,
            filename=filename,
            file_type=".csv",
            storage_uri="file:///x",
            uploaded_by=uuid4(),
            schema_json=schema,
            status=status,
            created_at=datetime.now(UTC) - timedelta(days=age),
        )
    )
    if status is DocumentStatus.READY:
        for name, rows in tables.items():
            await repositories.store.store_rows(document.id, org_id, name, rows)
    return document


@pytest.fixture
def repositories() -> InMemoryRepositories:
    return InMemoryRepositories()


@pytest.fixture
def answerers() -> dict[AnswerMode, AsyncMock]:
    mocks = {mode: AsyncMock(spec=TabularAnswerer) for mode in AnswerMode}
    for mock in mocks.values():
        mock.answer.return_value = TOTAL
    return mocks


def _retriever(
    repositories: InMemoryRepositories,
    selector: ColumnSelectionStrategy,
    answerers: dict[AnswerMode, Any],
) -> TabularRetriever:
    return TabularRetriever(repositories.documents, repositories.profiles, selector, answerers)


@pytest.mark.parametrize("mode", AnswerMode)
async def test_the_selected_mode_decides_who_answers(
    repositories: InMemoryRepositories, answerers: dict[AnswerMode, AsyncMock], mode: AnswerMode
) -> None:
    document = await _add(repositories, "sales.csv")
    retriever = _retriever(repositories, _Selector(_pick("sales", mode)), answerers)

    (result,) = await retriever.retrieve("Q?", 5, ROWS)

    assert isinstance(result, TableResult) and isinstance(result, RetrievedChunk)
    assert result.answer is TOTAL
    assert (result.document_id, result.source, result.page) == (document.id, "sales.csv", None)
    assert result.score == 0.9
    assert "The sum of Revenue is 30.5." in result.content
    (other,) = set(AnswerMode) - {mode}
    answerers[other].answer.assert_not_awaited()
    question, document_id, org_id, selection, profiles = answerers[mode].answer.await_args.args
    assert (question, document_id, org_id) == ("Q?", document.id, ORG)
    # The answerer gets the table under its real name, not under its label.
    assert (selection.table_name, selection.file_name) == (None, "sales.csv")
    assert [(p.table_name, p.column_name) for p in profiles] == [(None, "Revenue")]


async def test_all_ready_spreadsheets_of_the_org_are_compared_at_once(
    repositories: InMemoryRepositories, answerers: dict[AnswerMode, AsyncMock]
) -> None:
    rows = [{"Revenue": 1.0}]
    book = await _add(repositories, "book.xlsx", {"North": rows, "South": rows}, age=1)
    await _add(repositories, "sales.csv", age=3)
    await _add(repositories, "sales.csv", age=2)
    await _add(repositories, "foreign.csv", org_id="org-2")
    await _add(repositories, "pending.csv", status=DocumentStatus.PROCESSING)
    await _add(repositories, "deleted.csv", status=DocumentStatus.DELETING)
    selector = _Selector(_pick("book: South"))

    (result,) = await _retriever(repositories, selector, answerers).retrieve("Q?", 5, ROWS)

    assert [p.table_name for p in selector.shown] == [
        "book: North",
        "book: South",
        "sales",
        "sales (2)",
    ]
    assert result.document_id == book.id
    assert answerers[AnswerMode.ANALYTICAL].answer.await_args.args[3].table_name == "South"


async def test_the_filters_are_obeyed(
    repositories: InMemoryRepositories, answerers: dict[AnswerMode, AsyncMock]
) -> None:
    rows = [{"Revenue": 1.0}]
    book = await _add(repositories, "book.xlsx", {"North": rows, "South": rows}, age=1)
    await _add(repositories, "sales.csv", age=2)
    selector = _Selector(None)
    retriever = _retriever(repositories, selector, answerers)

    async def shown(**changes: Any) -> list[str | None]:
        selector.shown = []
        assert await retriever.retrieve("Q?", 5, replace(ROWS, **changes)) == []
        return [p.table_name for p in selector.shown]

    assert await shown(kind=None) == ["book: North", "book: South", "sales"]
    assert await shown(doc_id=book.id) == ["book: North", "book: South"]
    assert await shown(source="sales.csv") == ["sales"]
    assert await shown(table_name="South") == ["book: South"]
    # A table is no passage of text, and has neither pages nor stored chunks.
    assert await shown(kind=ChunkKind.TEXT) == []
    assert await shown(page=1) == []
    assert await shown(chunk_id=uuid4()) == []
    assert await shown(org_id="org-2") == []


@pytest.mark.parametrize("pick", [None, ColumnSelectionError("down")])
async def test_a_question_about_no_spreadsheet_finds_nothing(
    repositories: InMemoryRepositories, answerers: dict[AnswerMode, AsyncMock], pick: Any
) -> None:
    await _add(repositories, "sales.csv")

    assert await _retriever(repositories, _Selector(pick), answerers).retrieve("Q?", 5, ROWS) == []


async def test_a_low_confidence_pick_is_not_computed_with(
    repositories: InMemoryRepositories, answerers: dict[AnswerMode, AsyncMock]
) -> None:
    await _add(repositories, "sales.csv")
    selector = _Selector(_pick("sales", confidence=0.69))

    (result,) = await _retriever(repositories, selector, answerers).retrieve("Q?", 5, ROWS)

    assert isinstance(result, TableResult) and not result.answer.is_answered
    assert "unclear" in result.content and "Revenue" in result.content
    for mock in answerers.values():
        mock.answer.assert_not_awaited()


async def test_failures_keep_to_the_errors_of_the_interface(
    repositories: InMemoryRepositories, answerers: dict[AnswerMode, AsyncMock]
) -> None:
    await _add(repositories, "sales.csv")
    retriever = _retriever(repositories, _Selector(_pick("sales")), answerers)
    answerer = answerers[AnswerMode.ANALYTICAL]

    for cause in (EmbeddingProviderError("down"), VectorStoreError("down")):
        error = TabularAnswerError("no search")
        error.__cause__ = cause
        answerer.answer.side_effect = error
        with pytest.raises(type(cause), match="down"):
            await retriever.retrieve("Q?", 5, ROWS)

    error = TabularAnswerError("no conditions")
    error.__cause__ = LLMProviderError("down")
    answerer.answer.side_effect = error
    (result,) = await retriever.retrieve("Q?", 5, ROWS)
    assert isinstance(result, TableResult) and not result.answer.is_answered

    for query, top_k in ((" ", 5), ("Q?", 0)):
        with pytest.raises(ValueError):
            await retriever.retrieve(query, top_k, ROWS)


async def test_naming_the_file_picks_its_table_and_is_no_condition(
    repositories: InMemoryRepositories,
) -> None:
    """With the real selector and answerer: neither may stumble over the file's name."""
    await _add(repositories, "sales_2023.csv", {None: [{"Revenue": 1.0}]})
    await _add(repositories, "sales_2024.csv", {None: [{"Revenue": 10.5}, {"Revenue": 20.0}]})
    llm = ConditionReadingLLM()  # fails if it is asked
    retriever = _retriever(
        repositories,
        EmbeddingMatchColumnSelector(WordEmbeddingProvider()),
        {AnswerMode.ANALYTICAL: RowLookupAnswerer(repositories.store, FilterExtractor(llm))},
    )

    (named,) = await retriever.retrieve("What is the total revenue in sales_2024?", 5, ROWS)
    (unnamed,) = await retriever.retrieve("What is the total revenue?", 5, ROWS)

    assert isinstance(named, TableResult) and isinstance(unnamed, TableResult)
    assert (named.source, named.answer.value) == ("sales_2024.csv", 30.5)
    assert not unnamed.answer.is_answered

    # Part of the name may well be a condition, so it isn't passed over.
    llm.replies = [{"unsupported": ["2024"]}]
    (partly,) = await retriever.retrieve("What is the total revenue in 2024?", 5, ROWS)
    assert isinstance(partly, TableResult) and not partly.answer.is_answered


async def test_long_results_are_cut_in_the_content_only(
    repositories: InMemoryRepositories, answerers: dict[AnswerMode, AsyncMock]
) -> None:
    await _add(repositories, "sales.csv")
    rows = tuple({"Revenue": f"{n} {'x' * 290}"} for n in range(100))
    answer = TabularAnswer(None, ("Revenue",), row_count=250, rows=rows)
    answerers[AnswerMode.ANALYTICAL].answer.return_value = answer
    retriever = _retriever(repositories, _Selector(_pick("sales")), answerers)

    (result,) = await retriever.retrieve("Q?", 5, ROWS)

    assert "Only the first 100 of 250 rows are shown." in result.content
    assert "other" in result.content.splitlines()[-1]
    assert len(result.content) < 25_000
    assert isinstance(result, TableResult) and result.answer.rows == rows


# --- TabularFirstRetriever ----------------------------------------------------


def _table(answer: TabularAnswer) -> TableResult:
    return TableResult(uuid4(), uuid4(), "", "sales.csv", None, 0.9, answer)


async def _combine(
    tables: list[TableResult], passages: list[RetrievedChunk], top_k: int = 5
) -> tuple[list[RetrievedChunk], AsyncMock, AsyncMock]:
    tabular, semantic = AsyncMock(spec=TabularRetriever), AsyncMock(spec=IRetriever)
    tabular.retrieve.return_value, semantic.retrieve.return_value = tables, passages
    filters = ChunkFilter(org_id=ORG)
    found = await TabularFirstRetriever(tabular, semantic).retrieve("Q?", top_k, filters)
    tabular.retrieve.assert_awaited_once_with("Q?", top_k, ROWS)
    if semantic.retrieve.await_count:
        semantic.retrieve.assert_awaited_once_with("Q?", top_k, filters)
    return found, tabular, semantic


async def test_a_computed_result_is_returned_alone() -> None:
    table = _table(TOTAL)

    found, _, semantic = await _combine([table], [PASSAGE])

    assert found == [table]
    semantic.retrieve.assert_not_awaited()


async def test_without_a_result_passages_are_used_and_the_reason_is_kept() -> None:
    table = _table(TabularAnswer(None, (), unresolved=(UnresolvedPart(None, "No."),)))

    assert (await _combine([], [PASSAGE] * 5))[0] == [PASSAGE] * 5
    assert (await _combine([table], [PASSAGE] * 5))[0] == [*[PASSAGE] * 4, table]
    assert (await _combine([table], [PASSAGE], top_k=1))[0] == [PASSAGE]
    assert (await _combine([table], [], top_k=1))[0] == [table]
