"""`CsvLoader` — the `BaseLoader` for `.csv` files (STORY-026).

Content is the file's text verbatim; `RawDocument.schema` describes its one
table and `RawDocument.tables` holds its rows. The first non-empty line is the
header. The delimiter is a comma.
"""

from __future__ import annotations

import io
import re
from datetime import datetime
from typing import Any, BinaryIO

import pandas as pd
from pandas.errors import EmptyDataError

from app.domain.ingestion.loaders.base import BaseLoader, RawDocument
from app.domain.ingestion.loaders.tabular import is_blank, read_table, table_schema

#: Placeholders for "no value", ignored when they stand between typed values.
_MISSING = {"na", "n/a", "nan", "null", "none", "-"}
_BOOLEANS = {"true": True, "false": False}
#: Digits that are a code rather than a quantity: `02134`, a 20-digit account
#: number. Converting them would lose the leading zero or some precision.
_CODE = re.compile(r"[+-]?(0\d+|\d{19,})")
_INTEGER = re.compile(r"[+-]?\d+")
_FLOAT = re.compile(r"[+-]?(\d+\.?\d*|\.\d+)([eE][+-]?\d+)?")
#: Only ISO dates: `03/04/2024` is a different day depending on the country.
_ISO_DATE = re.compile(r"\d{4}-\d{2}-\d{2}([T ]\d{2}:\d{2}.*)?")


class CsvLoader(BaseLoader):
    """Loads `.csv` files as text plus the schema and rows of their table."""

    def load(self, file: BinaryIO, *, filename: str) -> RawDocument:
        content = file.read().decode("utf-8-sig", errors="replace")
        rows = _read_rows(content)
        tables = []
        if rows:
            header, *data = rows
            columns = [_typed([row[index] for row in data]) for index in range(len(header))]
            tables.append(read_table(header, columns))
        return RawDocument(
            content=content,
            metadata={
                "source": filename,
                "file_type": ".csv",
                "char_count": len(content),
                "table_count": len(tables),
            },
            schema={"tables": [table_schema(table) for table in tables]},
            tables=tables,
        )


def _read_rows(content: str) -> list[list[Any]]:
    """Every non-empty line's cells, as text (NaN if blank).

    Read as text because letting pandas pick types would already turn `02134`
    into 2134. A line with more cells than the first one raises `ParserError`.
    """
    try:
        frame = pd.read_csv(
            io.StringIO(content), header=None, dtype=str, keep_default_na=False, na_values=[""]
        )
    except EmptyDataError:
        return []
    return [row for row in frame.to_numpy().tolist() if not all(map(is_blank, row))]


def _typed(cells: list[Any]) -> list[Any]:
    """Convert a column's text to the one type that all its values have.

    A column that fits no type stays text, including any `NA`-like values: in a
    list of country codes `NA` is Namibia.
    """
    texts = [None if is_blank(cell) else cell.strip() for cell in cells]
    present = [text for text in texts if text is not None and text.lower() not in _MISSING]
    if not present:
        return [None] * len(cells)

    convert: Any
    if any(_CODE.fullmatch(text) for text in present):
        return cells
    if all(text.lower() in _BOOLEANS for text in present):
        convert = _to_bool
    elif all(_INTEGER.fullmatch(text) for text in present):
        convert = int
    elif all(_FLOAT.fullmatch(text) for text in present):
        convert = float
    elif all(_ISO_DATE.fullmatch(text) for text in present):
        convert = datetime.fromisoformat
    else:
        return cells
    try:
        return [
            None if text is None or text.lower() in _MISSING else convert(text) for text in texts
        ]
    except ValueError:  # Looks like a date but isn't one, e.g. 2024-02-31.
        return cells


def _to_bool(text: str) -> bool:
    return _BOOLEANS[text.lower()]
