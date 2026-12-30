"""Golden-file tests of column selection (STORY-030, plan §10).

They run the real `FallbackColumnSelector` chain. The LLM is scripted, so cases
with an `llm` answer prove that the question is handed over and the answer
mapped back, not that a real model would choose those columns.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from app.domain.processing import (
    MIN_CONFIDENCE,
    AggregateFunction,
    Aggregation,
    AnswerMode,
    EmbeddingMatchColumnSelector,
    FallbackColumnSelector,
    TabularColumnProfile,
)
from app.domain.processing.llm_column_selector import LLMFunctionCallColumnSelector
from tests.fakes import ColumnChoosingLLM, WordEmbeddingProvider

GOLDEN = json.loads(
    (Path(__file__).parent / "golden" / "column_selection.json").read_text(encoding="utf-8")
)


def _profiles(schema: str) -> list[TabularColumnProfile]:
    document_id = uuid4()
    return [
        TabularColumnProfile(document_id, table["table"], name, dtype, description, samples)
        for table in GOLDEN["schemas"][schema]
        for name, dtype, description, samples in table["columns"]
    ]


def _aggregation(expected: list[Any] | None) -> Aggregation | None:
    return expected and Aggregation(AggregateFunction(expected[0]), expected[1])


def test_the_golden_file_covers_what_the_story_asks_for() -> None:
    cases = GOLDEN["cases"]
    assert len({(case["schema"], case["question"]) for case in cases}) >= 10
    sales, expenses = GOLDEN["schemas"]["finance_workbook"]
    assert "Amount" in {c[0] for c in sales["columns"]} & {c[0] for c in expenses["columns"]}


@pytest.mark.parametrize("case", GOLDEN["cases"], ids=lambda case: case["id"])
async def test_golden_case(case: dict[str, Any]) -> None:
    llm = ColumnChoosingLLM(case.get("llm"))
    selector = FallbackColumnSelector(
        [
            EmbeddingMatchColumnSelector(WordEmbeddingProvider()),
            LLMFunctionCallColumnSelector(llm),
        ]
    )

    selection = await selector.select(case["question"], _profiles(case["schema"]))

    expected = case["expected"]
    assert selection is not None
    assert selection.table_name == expected["table"]
    assert selection.columns == tuple(expected["columns"])
    assert selection.mode is AnswerMode(expected["mode"])
    assert selection.aggregation == _aggregation(expected["aggregation"])
    assert selection.confidence >= MIN_CONFIDENCE
    assert len(llm.prompts) == ("llm" in case)
