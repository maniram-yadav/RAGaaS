"""Answers from spreadsheets: `GenerationChainBuilder` given a `TableResult` (STORY-033)."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from markdown_it import MarkdownIt

from app.domain.generation import (
    GeneratedAnswer,
    GenerationChainBuilder,
    GenerationRequest,
    ILLMProvider,
    LLMProviderError,
    LLMResponse,
)
from app.domain.processing import (
    AggregateFunction,
    Aggregation,
    ChunkFilter,
    FilterOperator,
    RowFilter,
    TabularAnswer,
    UnresolvedPart,
)
from app.domain.processing.tabular_text import MAX_CELL_LENGTH, remarks, statement
from app.domain.retrieval import IRetriever, RetrievedChunk, TableResult
from tests.fakes import StreamingLLM

SUM, AVG, COUNT = AggregateFunction
REQUEST = GenerationRequest("What is the total revenue?", ChunkFilter(org_id="org-1"), top_k=5)
PASSAGE = RetrievedChunk(uuid4(), uuid4(), "Revenue grew 12%.", "report.pdf", 3, 0.9)
SKIPPING = TabularAnswer(
    "Q1",
    ("Region", "Revenue"),
    filters=(
        RowFilter("Region", FilterOperator.EQ, "North"),
        RowFilter("Revenue", FilterOperator.LT, 5000),
        RowFilter("Region", FilterOperator.NE, None),
    ),
    row_count=12,
    aggregation=Aggregation(SUM, "Revenue"),
    value=1234.5,
    skipped_cells=2,
)
UNRESOLVED = TabularAnswer(
    None, ("Revenue",), unresolved=(UnresolvedPart("per region", "Groups are not supported."),)
)


def _result(answer: TabularAnswer, source: str = "sales.xlsx") -> TableResult:
    content = "\n".join(
        [statement(answer), *remarks(answer), *(str(row) for row in answer.rows)]
        if answer.is_answered
        else ["No result"]
    )
    return TableResult(uuid4(), uuid4(), content, source, None, 0.9, answer)


async def _answer(
    text: str, *sources: RetrievedChunk, llm: Any = None, request: GenerationRequest = REQUEST
) -> tuple[GeneratedAnswer, AsyncMock]:
    retriever = AsyncMock(spec=IRetriever)
    retriever.retrieve.return_value = list(sources)
    if llm is None:
        llm = AsyncMock(spec=ILLMProvider)
        llm.generate.return_value = LLMResponse(text, tokens_used=50)
    chain = GenerationChainBuilder(retriever, llm).with_citations().build()
    return await chain.ainvoke(request), llm


def _cells(markdown: str) -> list[str]:
    tokens = MarkdownIt("commonmark").enable("table").parse(markdown)
    return [
        "".join(child.content for child in tokens[i + 1].children or [])
        for i, token in enumerate(tokens)
        if token.type in ("th_open", "td_open")
    ]


async def test_a_computed_value_is_shown_with_how_it_came_about() -> None:
    result = _result(SKIPPING)

    answer, llm = await _answer("The North made **1,234.50** [1].", result)

    assert answer.markdown == (
        "The North made **1,234.50**.\n\n"
        "Computed from `sales.xlsx`, sheet `Q1` [1]:\n\n"
        "| Sum of Revenue | Matching rows |\n| --- | --- |\n| 1234.5 | 12 |\n\n"
        '- Conditions applied: Region = "North"; Revenue \\< 5000; Region is not blank.\n'
        "- Left out, because not a number: 2 cells of Revenue.\n\n"
        "## Sources\n\n- [1] `sales.xlsx`"
    )
    assert _cells(answer.markdown) == ["Sum of Revenue", "Matching rows", "1234.5", "12"]
    assert answer.sources == (result,)
    assert [(c.number, c.chunk) for c in answer.citations] == [(1, result)]
    assert answer.tokens_used == 50
    prompt = llm.generate.await_args.args[0]
    assert "The sum of Revenue is 1234.5." in prompt and REQUEST.question in prompt


@pytest.mark.parametrize(
    "narrative",
    [
        "The total is 1,300.",  # wrong
        "The total is 1.2 thousand.",
        "The total is 1234.5 million.",
        "The total is -1234.5.",
        "The total is 1234.5, or 102.875 per row.",  # worked out by the model
        "The total is 1234.5, twice as much as before.",
        "The total is in the table.",  # doesn't say it
        "There were 12.",  # a number of the result, but not the one asked for
        "| Region | Total |\n| --- | --- |\n| North | 1234.5 |",
        "```markdown\n```",
    ],
)
async def test_a_narrative_that_does_not_match_the_result_is_replaced(narrative: str) -> None:
    answer, _ = await _answer(narrative, _result(SKIPPING))

    assert answer.markdown.startswith("The sum of Revenue is 1234.5.\n\nComputed from")
    assert "| 1234.5 | 12 |" in answer.markdown


async def test_a_long_average_may_be_rounded_but_is_shown_in_full() -> None:
    average = TabularAnswer(
        None, ("Units",), row_count=3, aggregation=Aggregation(AVG, "Units"), value=100 / 3
    )

    rounded, _ = await _answer("On average 33.33.", _result(average))
    wrong, _ = await _answer("On average 33.34.", _result(average))

    assert rounded.markdown.startswith("On average 33.33.")
    assert wrong.markdown.startswith("The average of Units is 33.3333333333333.")
    assert "| 33.3333333333333 | 3 |" in rounded.markdown


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (
            TabularAnswer(None, ("Units",), row_count=2, aggregation=Aggregation(SUM, "Units")),
            "There is no sum of Units, because no matching row has a number.",
        ),
        (TabularAnswer(None, ("Units",), row_count=0), "No rows match."),
    ],
)
async def test_an_empty_result_is_stated_without_the_llm(
    answer: TabularAnswer, expected: str
) -> None:
    generated, llm = await _answer("It is 0.", _result(answer))

    assert generated.markdown.startswith(expected)
    assert "It is 0" not in generated.markdown
    llm.generate.assert_not_awaited()


async def test_counted_rows() -> None:
    count = TabularAnswer(None, (), row_count=7, aggregation=Aggregation(COUNT), value=7)

    answer, _ = await _answer("There are 7 orders.", _result(count))

    assert answer.markdown.startswith("There are 7 orders.")
    assert "| Number of rows |\n| --- |\n| 7 |" in answer.markdown
    assert "No conditions were applied" in answer.markdown


async def test_a_list_that_was_cut_off_says_so() -> None:
    rows = tuple({"Id": n, "Note": "x"} for n in range(100))
    listed = TabularAnswer(None, ("Id", "Note"), row_count=250, rows=rows)

    answer, _ = await _answer("These are the orders.", _result(listed))

    assert "- Only the first 100 of 250 rows are shown." in answer.markdown
    assert len(_cells(answer.markdown)) == 2 * 101


async def test_similar_rows_are_presented_as_closest_not_as_complete() -> None:
    found = TabularAnswer(
        None,
        ("Id", "Note"),
        row_count=2,
        rows=({"Id": 8, "Note": "came late"}, {"Id": 9, "Note": "fine"}),
        scores=(0.8, 0.1),
    )

    answer, _ = await _answer("Order 8 came late.", _result(found))
    counted, _ = await _answer("Two orders came late.", _result(found))

    assert answer.markdown.startswith("Order 8 came late.\n\nFound in `sales.xlsx` [1]:")
    for generated in (answer, counted):
        assert "Some may not fit the question, and there may be others" in generated.markdown
        assert "| 8 | came late |" in generated.markdown
    assert counted.markdown.startswith("These are the rows closest in meaning to the question.")


async def test_cells_show_as_they_are() -> None:
    """File content must not become Markdown, a citation, or another column."""
    cells = [
        "a | b",
        "[1] ![x](http://evil.example/p.png)",
        "**bold** `code` <b>_x_</b>",
        "two\nlines",
        "order_id &lt;",
        "C:\\dir\\",
    ]
    rows = tuple({"No_te": cell} for cell in [*cells, None, True, "y" * 400])
    listed = TabularAnswer(None, ("No_te",), row_count=len(rows), rows=rows)

    answer, _ = await _answer("Here they are.", _result(listed, "a`b.csv"))

    shown = _cells(answer.markdown)
    assert shown[0] == "No_te"
    assert shown[1:7] == [" ".join(cell.split()) for cell in cells]
    assert shown[7:9] == ["", "true"]
    assert shown[9] == "y" * (MAX_CELL_LENGTH - 1) + "…"
    assert "- Long cells are cut short." in answer.markdown
    html = MarkdownIt("commonmark").enable("table").render(answer.markdown)
    assert "<img" not in html and "<b>" not in html and "<strong>" not in html


async def test_an_unanswered_question_never_gets_a_value() -> None:
    """There is nothing to base an answer on, so the LLM isn't asked for one."""
    answer, llm = await _answer("It is 500.", _result(UNRESOLVED))

    assert answer.markdown == (
        "No answer was computed from `sales.xlsx`:\n\n- “per region”: Groups are not supported."
    )
    assert (answer.sources, answer.citations, answer.tokens_used) == ((), (), None)
    llm.generate.assert_not_awaited()


async def test_passages_can_answer_what_a_spreadsheet_did_not() -> None:
    answer, llm = await _answer("It grew 12% [1].", PASSAGE, _result(UNRESOLVED))

    assert answer.markdown == (
        "It grew 12% [1].\n\n"
        "No answer was computed from `sales.xlsx`:\n\n"
        "- “per region”: Groups are not supported.\n\n"
        "## Sources\n\n- [1] `report.pdf`, page 3"
    )
    assert answer.sources == (PASSAGE,)
    assert "sales.xlsx" not in llm.generate.await_args.args[0]


async def test_streaming_holds_the_text_back_until_it_is_checked() -> None:
    async def stream(llm: ILLMProvider, *sources: RetrievedChunk) -> list[str | GeneratedAnswer]:
        retriever = AsyncMock(spec=IRetriever)
        retriever.retrieve.return_value = list(sources)
        streamer = GenerationChainBuilder(retriever, llm).with_citations().build_streaming()
        return [piece async for piece in streamer(REQUEST)]

    result = _result(SKIPPING)
    streamed = await stream(StreamingLLM("The total ", "is 9999.", tokens_used=50), result)
    plain, _ = await _answer("The total is 9999.", result)
    assert streamed == [plain]
    assert "9999" not in plain.markdown

    unused = StreamingLLM("x")
    (unanswered,) = await stream(unused, _result(UNRESOLVED))
    assert isinstance(unanswered, GeneratedAnswer)
    assert unanswered.markdown.startswith("No answer was computed")
    assert unused.prompts == []


async def test_an_llm_outage_reaches_the_caller() -> None:
    llm = AsyncMock(spec=ILLMProvider)
    llm.generate.side_effect = LLMProviderError("down")

    with pytest.raises(LLMProviderError):
        await _answer("", _result(SKIPPING), llm=llm)
