"""Unit tests for `ColumnProfilerService` (STORY-028), with a mocked LLM."""

from __future__ import annotations

import json
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.domain.generation import ILLMProvider, LLMProviderError, LLMResponse
from app.domain.ingestion.entities import Document
from app.domain.ingestion.errors import DocumentNotFoundError
from app.domain.ingestion.loaders import LoaderFactory
from app.domain.processing import InvalidColumnDescriptionsError
from app.domain.processing.column_profiler import (
    COLUMNS_PER_PROMPT,
    MAX_ATTEMPTS,
    ColumnProfilerService,
)
from tests.fakes import (
    ColumnDescribingLLM,
    InMemoryDocumentRepository,
    InMemoryTabularProfileRepository,
)

FIXTURES_DIR = Path(__file__).parents[1] / "ingestion" / "loaders" / "fixtures"


@pytest.fixture
def documents() -> InMemoryDocumentRepository:
    return InMemoryDocumentRepository()


@pytest.fixture
def profiles(documents: InMemoryDocumentRepository) -> InMemoryTabularProfileRepository:
    return InMemoryTabularProfileRepository(documents)


def _table(name: str | None, *columns: str) -> dict[str, Any]:
    return {
        "name": name,
        "row_count": 2,
        "columns": [
            {"name": column, "dtype": "string", "sample_values": [f"{column}-1", f"{column}-2"]}
            for column in columns
        ],
        "sample_rows": [[f"{column}-{row}" for column in columns] for row in (1, 2)],
    }


async def _document(
    documents: InMemoryDocumentRepository, *tables: dict[str, Any], filename: str = "sales.xlsx"
) -> Document:
    return await documents.create(
        Document(
            org_id="org-1",
            filename=filename,
            file_type=Path(filename).suffix,
            storage_uri="fake://a",
            uploaded_by=uuid4(),
            schema_json={"tables": list(tables)},
        )
    )


def _llm(*answers: str | Exception) -> AsyncMock:
    llm = AsyncMock(spec=ILLMProvider)
    llm.generate.side_effect = [
        answer if isinstance(answer, Exception) else LLMResponse(answer) for answer in answers
    ]
    return llm


async def test_the_prompt_shows_the_table_its_columns_and_its_sample_rows(
    documents: InMemoryDocumentRepository, profiles: InMemoryTabularProfileRepository
) -> None:
    document = await _document(
        documents,
        {
            "name": "Q1 Sales",
            "row_count": 2,
            "columns": [
                {"name": "rev", "dtype": "float", "sample_values": [10.5, 20]},
                {"name": "région", "dtype": "string", "sample_values": ["Nord"]},
            ],
            "sample_rows": [[10.5, "Nord"], [20, None]],
        },
    )
    llm = ColumnDescribingLLM()

    await ColumnProfilerService(llm, profiles).profile(document)

    (prompt,) = llm.prompts
    assert prompt.endswith(
        """\
like {"1": "...", "2": "..."}.

File: "sales.xlsx"
Table: "Q1 Sales"

Columns:
1. {"name": "rev", "type": "float", "sample_values": [10.5, 20]}
2. {"name": "région", "type": "string", "sample_values": ["Nord"]}

Sample rows, with cells in the order of the columns:
[10.5, "Nord"]
[20, null]

JSON:"""
    )


async def test_file_content_cannot_imitate_the_layout_of_the_prompt(
    documents: InMemoryDocumentRepository, profiles: InMemoryTabularProfileRepository
) -> None:
    name = "a\n2. {fake}\nTable: other " + "x" * 5000
    table = _table("s\nColumns:", name)
    # The loaders cut sample text to 200 characters, but not column names.
    table["columns"][0]["sample_values"] = ["v\nSample rows"]
    table["sample_rows"] = [["v\nSample rows"]]
    document = await _document(documents, table)
    llm = ColumnDescribingLLM()

    (profile,) = await ColumnProfilerService(llm, profiles).profile(document)

    (prompt,) = llm.prompts
    assert "\n2. " not in prompt
    assert prompt.count("\nTable: ") == prompt.count("\nColumns:") == 1
    assert "x" * 201 not in prompt
    assert profile.column_name == name  # only the prompt cuts it


@pytest.mark.parametrize("filename", ["sample.csv", "sample.xlsx"])
async def test_every_column_of_a_real_schema_is_profiled(
    documents: InMemoryDocumentRepository,
    profiles: InMemoryTabularProfileRepository,
    filename: str,
) -> None:
    content = BytesIO((FIXTURES_DIR / filename).read_bytes())
    schema = (
        LoaderFactory.get_loader(Path(filename).suffix).load(content, filename=filename).schema
    )
    assert schema is not None
    document = await _document(documents, *schema["tables"], filename=filename)

    returned = await ColumnProfilerService(ColumnDescribingLLM(), profiles).profile(document)

    stored = await profiles.get_by_document(document.id, "org-1")
    assert stored == returned
    assert [
        (p.document_id, p.table_name, p.column_name, p.dtype, p.sample_values) for p in stored
    ] == [
        (document.id, table["name"], column["name"], column["dtype"], column["sample_values"])
        for table in schema["tables"]
        for column in table["columns"]
    ]
    assert all(p.description.startswith(p.column_name) for p in stored)


async def test_both_sheets_of_a_workbook_are_profiled_under_their_own_name(
    documents: InMemoryDocumentRepository, profiles: InMemoryTabularProfileRepository
) -> None:
    """AC2, with a column name that exists on both sheets."""
    document = await _document(
        documents, _table("Sales", "id", "revenue"), _table("Customers", "id")
    )

    await ColumnProfilerService(ColumnDescribingLLM(), profiles).profile(document)

    assert [
        (p.table_name, p.column_name, p.description)
        for p in await profiles.get_by_document(document.id, "org-1")
    ] == [
        ("Sales", "id", 'id in "Sales"'),
        ("Sales", "revenue", 'revenue in "Sales"'),
        ("Customers", "id", 'id in "Customers"'),
    ]


async def test_a_csv_has_no_table_name(
    documents: InMemoryDocumentRepository, profiles: InMemoryTabularProfileRepository
) -> None:
    document = await _document(documents, _table(None, "id"), filename="a.csv")

    (profile,) = await ColumnProfilerService(ColumnDescribingLLM(), profiles).profile(document)

    assert (profile.table_name, profile.description) == (None, "id in (none)")


async def test_a_wide_table_is_described_in_batches(
    documents: InMemoryDocumentRepository, profiles: InMemoryTabularProfileRepository
) -> None:
    names = [f"c{number}" for number in range(COLUMNS_PER_PROMPT + 2)]
    document = await _document(documents, _table("Wide", *names))
    llm = ColumnDescribingLLM()

    stored = await ColumnProfilerService(llm, profiles).profile(document)

    assert [(p.column_name, p.description) for p in stored] == [
        (name, f'{name} in "Wide"') for name in names
    ]
    assert len(llm.prompts) == 2
    # The sample rows are cut to the columns of the batch, too.
    last = names[COLUMNS_PER_PROMPT:]
    assert json.dumps([f"{name}-1" for name in last]) in llm.prompts[1].splitlines()
    # The output limit follows the number of columns, not the chat setting.
    assert llm.max_tokens == [COLUMNS_PER_PROMPT * 100, 2 * 100]


async def test_a_file_without_tables_needs_no_llm(
    documents: InMemoryDocumentRepository, profiles: InMemoryTabularProfileRepository
) -> None:
    llm = _llm()

    assert await ColumnProfilerService(llm, profiles).profile(await _document(documents)) == []

    llm.generate.assert_not_awaited()


@pytest.mark.parametrize(
    "answer",
    [
        '{"2": "Second", "1": "First"}',
        '```json\n{"1": "First", "2": "Second"}\n```',
        'Here you go:\n{"1": " First\\n", "2": "Second"}\nAnything else?',
    ],
)
async def test_descriptions_are_mapped_by_number(
    documents: InMemoryDocumentRepository,
    profiles: InMemoryTabularProfileRepository,
    answer: str,
) -> None:
    document = await _document(documents, _table("S", "a", "b"))

    stored = await ColumnProfilerService(_llm(answer), profiles).profile(document)

    assert [(p.column_name, p.description) for p in stored] == [("a", "First"), ("b", "Second")]


UNUSABLE = [
    "I can't help with that.",
    '{"1": "First", "2": "Sec',  # cut short by the output limit
    '["First", "Second"]',
    '{"1": "First"}',
    '{"1": "First", "2": "Second", "3": "Third"}',
    '{"1": "First", "2": " "}',
    '{"1": "First", "2": null}',
    '{"a": "First", "b": "Second"}',
]


@pytest.mark.parametrize("unusable", UNUSABLE)
async def test_an_unusable_answer_is_asked_for_again(
    documents: InMemoryDocumentRepository,
    profiles: InMemoryTabularProfileRepository,
    unusable: str,
) -> None:
    document = await _document(documents, _table("S", "a", "b"))
    llm = _llm(unusable, '{"1": "First", "2": "Second"}')

    stored = await ColumnProfilerService(llm, profiles).profile(document)

    assert [p.description for p in stored] == ["First", "Second"]
    assert llm.generate.await_count == 2


@pytest.mark.parametrize(
    ("failure", "error"),
    [
        (["secret nonsense"] * MAX_ATTEMPTS, InvalidColumnDescriptionsError),
        ([LLMProviderError("status=429")], LLMProviderError),
    ],
)
async def test_a_failure_on_a_later_table_leaves_the_earlier_profiles_in_place(
    documents: InMemoryDocumentRepository,
    profiles: InMemoryTabularProfileRepository,
    failure: list[str | Exception],
    error: type[Exception],
) -> None:
    document = await _document(documents, _table("S", "a"), _table("T", "b"))
    earlier = await ColumnProfilerService(ColumnDescribingLLM(), profiles).profile(document)
    llm = _llm('{"1": "New"}', *failure)

    with pytest.raises(error) as caught:
        await ColumnProfilerService(llm, profiles).profile(document)

    assert "secret" not in str(caught.value)
    assert llm.generate.await_count == 1 + len(failure)
    assert await profiles.get_by_document(document.id, "org-1") == earlier


async def test_a_document_without_a_schema_is_refused(
    documents: InMemoryDocumentRepository, profiles: InMemoryTabularProfileRepository
) -> None:
    document = await _document(documents)
    document.schema_json = None

    with pytest.raises(ValueError, match="has no schema"):
        await ColumnProfilerService(_llm(), profiles).profile(document)


async def test_a_deleted_document_is_reported(
    documents: InMemoryDocumentRepository, profiles: InMemoryTabularProfileRepository
) -> None:
    document = await _document(documents, _table("S", "a"))
    await documents.delete(document.id)

    with pytest.raises(DocumentNotFoundError):
        await ColumnProfilerService(ColumnDescribingLLM(), profiles).profile(document)
