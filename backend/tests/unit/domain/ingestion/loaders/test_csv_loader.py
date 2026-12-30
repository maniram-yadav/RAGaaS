"""Unit tests for `CsvLoader` (STORY-026)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest

from app.domain.ingestion.loaders.base import BaseLoader, RawDocument
from app.domain.ingestion.loaders.csv_loader import CsvLoader

FIXTURE = Path(__file__).parent / "fixtures" / "sample.csv"


def _load(text: str | bytes) -> RawDocument:
    content = text.encode() if isinstance(text, str) else text
    return CsvLoader().load(io.BytesIO(content), filename="data.csv")


def _table(text: str | bytes) -> dict[str, Any]:
    result = _load(text)
    assert result.schema is not None
    (table,) = result.schema["tables"]
    json.dumps(table, allow_nan=False)
    return table


def _column(*cells: str) -> tuple[str, list[Any]]:
    """The dtype and samples of a column with `cells`, next to a filler column."""
    (_, column) = _table("filler,x\n" + "".join(f"f,{cell}\n" for cell in cells))["columns"]
    return column["dtype"], column["sample_values"]


def test_csv_loader_is_a_baseloader() -> None:
    assert isinstance(CsvLoader(), BaseLoader)


def test_infers_dtypes_and_samples_of_a_file_with_mixed_column_types() -> None:
    """The story's acceptance criterion, for CSV."""
    table = _table(FIXTURE.read_bytes())

    assert (table["name"], table["row_count"]) == (None, 4)
    assert [(c["name"], c["dtype"], c["sample_values"]) for c in table["columns"]] == [
        ("product", "string", ["Desk", "Chair", "Lamp, small"]),
        ("units", "integer", [10, 25]),
        ("price", "float", [199.5, 49.99, 15.0]),
        ("in_stock", "boolean", [True, False]),
        (
            "launched",
            "datetime",
            ["2024-01-15T00:00:00", "2024-02-20T00:00:00", "2024-03-05T00:00:00"],
        ),
        ("zip_code", "string", ["02134", "10001", "94105", "60601"]),
        ("notes", "empty", []),
        # Every CSV cell is text, so a column of no single type is text.
        ("grade", "string", ["1", "A", "2.5", "B"]),
    ]
    assert table["sample_rows"][2] == [
        "Lamp, small", None, 15.0, True, "2024-03-05T00:00:00", "94105", None, "2.5"
    ]  # fmt: skip


def test_returns_the_text_verbatim_with_metadata() -> None:
    result = _load("a,b\n1,\"x\ny\"\n")

    assert result.content == 'a,b\n1,"x\ny"\n'
    assert result.metadata == {
        "source": "data.csv",
        "file_type": ".csv",
        "char_count": len(result.content),
        "table_count": 1,
    }


@pytest.mark.parametrize(
    ("cells", "expected"),
    [
        (("007", "12"), ("string", ["007", "12"])),
        (("12345678901234567890",), ("string", ["12345678901234567890"])),
        (("0", "-5"), ("integer", [0, -5])),
        (("1", "2.5", "1e3"), ("float", [1.0, 2.5, 1000.0])),
        (("inf", "1"), ("string", ["inf", "1"])),
        (("1e999", "1"), ("float", [1.0])),  # overflows to infinity
        (("NA", "DE"), ("string", ["NA", "DE"])),
        (("NA", "3"), ("integer", [3])),
        (("NA", "n/a"), ("empty", [])),
        (("2024-02-31",), ("string", ["2024-02-31"])),
        (("03/04/2024",), ("string", ["03/04/2024"])),
        (("TRUE", "false"), ("boolean", [True, False])),
        (("1", "true"), ("string", ["1", "true"])),
    ],
)
def test_column_inference(cells: tuple[str, ...], expected: tuple[str, list[Any]]) -> None:
    assert _column(*cells) == expected


def test_a_column_name_without_values_is_kept_but_an_unused_column_is_not() -> None:
    table = _table("a,empty,,\n1,,x,\n")

    assert [(c["name"], c["dtype"]) for c in table["columns"]] == [
        ("a", "integer"),
        ("empty", "empty"),
        ("column_3", "string"),
    ]
    assert table["sample_rows"] == [[1, None, "x"]]


def test_repeated_column_names_are_made_unique() -> None:
    table = _table("a,a,a_2,a\n1,2,3,4\n")

    assert [c["name"] for c in table["columns"]] == ["a", "a_3", "a_2", "a_4"]


def test_samples_are_limited_in_number_and_length() -> None:
    table = _table("n,text\n" + "".join(f"{n},{'x' * 1000}\n" for n in range(50)))

    assert table["row_count"] == 50
    assert table["columns"][0]["sample_values"] == [0, 1, 2, 3, 4]
    assert len(table["sample_rows"]) == 5
    assert table["columns"][1]["sample_values"] == ["x" * 200]


def test_a_header_without_rows() -> None:
    table = _table("a,b\n")

    assert (table["row_count"], table["sample_rows"]) == (0, [])
    assert [c["dtype"] for c in table["columns"]] == ["empty", "empty"]


@pytest.mark.parametrize("text", ["", "\n\n", ",,\n"])
def test_a_file_without_any_value_has_no_tables(text: str) -> None:
    assert _load(text).schema == {"tables": []}


def test_a_byte_order_mark_is_not_part_of_the_first_name() -> None:
    assert _table(b"\xef\xbb\xbfcaf\xc3\xa9\n1\n")["columns"][0]["name"] == "caf\u00e9"


def test_a_line_with_too_many_cells_is_an_error_instead_of_lost_data() -> None:
    with pytest.raises(ValueError, match="Expected 2 fields"):
        _load("a,b\n1,2\n1,2,3\n")
