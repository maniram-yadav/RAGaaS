"""Tables and their schema, shared by the tabular loaders (plan §4.1).

`CsvLoader` and `ExcelLoader` only differ in how they get rows of cells out of
a file. `read_table()` turns those into a `TabularTable` holding every row, and
`table_schema()` turns that into the JSON-safe description that is stored as
`Document.schema_json`:

    {"tables": [{"name": str | None, "row_count": int,
                 "columns": [{"name": str, "dtype": str, "sample_values": [...]}],
                 "sample_rows": [[...], ...]}]}

A CSV file is one table without a name; a workbook has one table per non-empty
sheet. Cells of a sample row are in the order of `columns`.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Any

from pandas.api.types import infer_dtype

#: How many distinct values per column, and rows per table, a schema shows.
SAMPLE_SIZE = 5
#: Longer text is cut in samples, which are returned with every document.
MAX_SAMPLE_TEXT_LENGTH = 200

#: pandas' inferred type -> the name stored in the schema. Storing our own
#: names keeps persisted schemas independent of the pandas version. Anything
#: not listed is a column holding several kinds of value: `mixed`.
_DTYPE_NAMES = {
    "string": "string",
    "integer": "integer",
    "floating": "float",
    "mixed-integer-float": "float",
    "boolean": "boolean",
    "datetime": "datetime",
    "date": "datetime",
    "time": "time",
    "timedelta": "duration",
    "empty": "empty",
}


def is_blank(cell: Any) -> bool:
    """Whether `cell` holds no value: `None`, NaN, or only whitespace."""
    if isinstance(cell, str):
        return not cell.strip()
    return cell is None or (isinstance(cell, float) and math.isnan(cell))


@dataclass(slots=True)
class TabularTable:
    """One table of a file with all its cells.

    `name` and the keys of `columns` are the names used in the schema. The cells
    are kept by column, as parsed: a date is a `datetime`, for example.
    """

    # The sheet of a workbook; `None` for a CSV file.
    name: str | None
    row_count: int
    columns: dict[str, Sequence[Any]]

    def rows(self) -> Iterator[dict[str, Any]]:
        """Yield every row, in the order of the file, as column name -> JSON value.

        Text is complete, unlike in the schema's samples. Dates and times are
        ISO strings; blank cells, NaN and infinity are `None`. Rows are built
        one at a time, because a file may hold hundreds of thousands.
        """
        names = list(self.columns)
        for cells in zip(*self.columns.values(), strict=True):
            yield {
                name: _json_value(cell, max_length=None)
                for name, cell in zip(names, cells, strict=True)
            }


def read_table(
    header: Sequence[Any], columns: Sequence[Sequence[Any]], *, name: str | None = None
) -> TabularTable:
    """Build a table from its header cells and its data, column by column.

    A column with neither a name nor any value (a trailing comma, a formatted
    but unused spreadsheet column) is left out.
    """
    return TabularTable(
        name=name,
        row_count=len(columns[0]) if columns else 0,
        columns={
            column_name: values
            for column_name, cell, values in zip(
                _column_names(header), header, columns, strict=True
            )
            if not (is_blank(cell) and all(map(is_blank, values)))
        },
    )


def table_schema(table: TabularTable) -> dict[str, Any]:
    """Describe a table. A column without any value has the dtype `empty`."""
    return {
        "name": table.name,
        "row_count": table.row_count,
        "columns": [
            {
                "name": column_name,
                "dtype": _dtype(values),
                "sample_values": _sample_values(values),
            }
            for column_name, values in table.columns.items()
        ],
        "sample_rows": [
            [_json_value(values[index]) for values in table.columns.values()]
            for index in range(min(table.row_count, SAMPLE_SIZE))
        ],
    }


def _column_names(header: Sequence[Any]) -> list[str]:
    """Unique names: `column_<position>` if blank, a numeric suffix if repeated."""
    wanted = [
        f"column_{position}" if is_blank(cell) else str(_json_value(cell, max_length=None)).strip()
        for position, cell in enumerate(header, start=1)
    ]
    names: list[str] = []
    # Names from the file are reserved, so a generated one never takes them.
    taken = set(wanted)
    seen: set[str] = set()
    for name in wanted:
        unique, suffix = name, 2
        while unique in seen or (unique != name and unique in taken):
            unique, suffix = f"{name}_{suffix}", suffix + 1
        seen.add(unique)
        names.append(unique)
    return names


def _dtype(values: Sequence[Any]) -> str:
    present = [value for value in values if not is_blank(value)]
    return _DTYPE_NAMES.get(infer_dtype(present, skipna=True), "mixed")


def _sample_values(values: Sequence[Any]) -> list[Any]:
    """The first distinct values. `1` and `True` are equal but not the same value."""
    samples: list[Any] = []
    seen: set[tuple[type, Any]] = set()
    for value in values:
        sample = _json_value(value)
        key = (type(sample), sample)
        if sample is None or key in seen:
            continue
        seen.add(key)
        samples.append(sample)
        if len(samples) == SAMPLE_SIZE:
            break
    return samples


def _json_value(cell: Any, max_length: int | None = MAX_SAMPLE_TEXT_LENGTH) -> Any:
    """`cell` as a strictly JSON-serializable value (JSON has no NaN or infinity)."""
    if is_blank(cell) or (isinstance(cell, float) and not math.isfinite(cell)):
        return None
    if isinstance(cell, bool | int | float):
        return cell
    if isinstance(cell, datetime | date | time):
        return cell.isoformat()
    if isinstance(cell, timedelta):
        return str(cell)
    return str(cell)[:max_length]
