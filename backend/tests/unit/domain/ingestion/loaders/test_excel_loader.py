"""Unit tests for `ExcelLoader` (STORY-026)."""

from __future__ import annotations

import io
import json
from datetime import time, timedelta
from pathlib import Path
from typing import Any

import pytest
from openpyxl import Workbook

from app.domain.ingestion.loaders.base import BaseLoader, RawDocument
from app.domain.ingestion.loaders.excel_loader import ExcelLoader

FIXTURE = Path(__file__).parent / "fixtures" / "sample.xlsx"


def _load_fixture() -> RawDocument:
    with FIXTURE.open("rb") as file:
        return ExcelLoader().load(file, filename="report.xlsx")


def _tables(*rows: list[Any]) -> list[dict[str, Any]]:
    """The tables found in a workbook with `rows` on its only sheet."""
    workbook = Workbook()
    for row in rows:
        workbook.active.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    buffer.seek(0)
    schema = ExcelLoader().load(buffer, filename="data.xlsx").schema
    assert schema is not None
    json.dumps(schema, allow_nan=False)
    tables: list[dict[str, Any]] = schema["tables"]
    return tables


def test_excel_loader_is_a_baseloader() -> None:
    assert isinstance(ExcelLoader(), BaseLoader)


def test_infers_dtypes_and_samples_of_a_file_with_mixed_column_types() -> None:
    """The story's acceptance criterion, for XLSX."""
    schema = _load_fixture().schema
    assert schema is not None
    json.dumps(schema, allow_nan=False)
    table = schema["tables"][0]

    assert (table["name"], table["row_count"]) == ("Products", 4)
    assert [(c["name"], c["dtype"], c["sample_values"]) for c in table["columns"]] == [
        ("product", "string", ["Desk", "Chair", "Lamp, small"]),
        ("units", "integer", [10, 25]),
        ("price", "float", [199.5, 49.99, 15]),
        ("in_stock", "boolean", [True, False]),
        (
            "launched",
            "datetime",
            ["2024-01-15T00:00:00", "2024-02-20T00:00:00", "2024-03-05T00:00:00"],
        ),
        ("notes", "empty", []),
        ("grade", "mixed", [1, "A", 2.5, "B"]),
    ]
    assert table["sample_rows"][3] == ["Desk", 10, None, True, None, None, "B"]


def test_every_non_empty_sheet_is_a_table() -> None:
    result = _load_fixture()
    assert result.schema is not None

    assert [table["name"] for table in result.schema["tables"]] == ["Products", "Stores"]
    # This table starts at B3, and has a number as a column name.
    assert result.schema["tables"][1]["columns"] == [
        {"name": "city", "dtype": "string", "sample_values": ["Boston"]},
        {"name": "2023", "dtype": "integer", "sample_values": [7]},
    ]


def test_returns_the_sheets_as_csv_text_with_metadata() -> None:
    result = _load_fixture()

    products, stores = result.content.split("\f")
    assert products.startswith("product,units,price,")
    assert '"Lamp, small"' in products
    assert stores == ",city,2023\n,Boston,7\n"
    assert result.metadata == {
        "source": "report.xlsx",
        "file_type": ".xlsx",
        "char_count": len(result.content),
        "table_count": 2,
    }


@pytest.mark.parametrize(
    ("cells", "expected"),
    [
        (["007", "12"], ("string", ["007", "12"])),
        ([True, 1], ("mixed", [True, 1])),
        ([time(9, 30)], ("time", ["09:30:00"])),
        ([timedelta(hours=30)], ("duration", ["1 day, 6:00:00"])),
        (["#DIV/0!", 3], ("integer", [3])),
        (["  ", 3], ("integer", [3])),
    ],
)
def test_column_inference(cells: list[Any], expected: tuple[str, list[Any]]) -> None:
    (table,) = _tables(["filler", "x"], *(["f", cell] for cell in cells))

    column = table["columns"][1]
    assert (column["dtype"], column["sample_values"]) == expected


def test_rows_longer_than_the_header_keep_their_cells() -> None:
    (table,) = _tables(["a"], [1, "extra"], [2])

    assert [c["name"] for c in table["columns"]] == ["a", "column_2"]
    assert table["sample_rows"] == [[1, "extra"], [2, None]]


def test_an_empty_workbook_has_no_tables() -> None:
    assert _tables() == []
