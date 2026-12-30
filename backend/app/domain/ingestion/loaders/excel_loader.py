"""`ExcelLoader` — the `BaseLoader` for `.xlsx` files (STORY-026).

Every non-empty sheet is one table whose first non-empty row is the header.
Content is each sheet as CSV text, separated by a form feed like PDF pages;
`RawDocument.schema` describes the tables and `RawDocument.tables` holds their
rows. Formulas count as the result Excel
last saved for them.
"""

from __future__ import annotations

import csv
import io
from collections.abc import Iterable
from typing import Any, BinaryIO

from openpyxl import load_workbook
from openpyxl.cell.cell import ERROR_CODES

from app.domain.ingestion.loaders.base import BaseLoader, RawDocument
from app.domain.ingestion.loaders.tabular import TabularTable, is_blank, read_table, table_schema


class ExcelLoader(BaseLoader):
    """Loads `.xlsx` files as text plus the schema and rows of every sheet."""

    def load(self, file: BinaryIO, *, filename: str) -> RawDocument:
        texts: list[str] = []
        tables: list[TabularTable] = []
        workbook = load_workbook(file, read_only=True, data_only=True)
        try:
            for sheet in workbook.worksheets:
                # Some programs save a wrong sheet size, which would cut off cells.
                sheet.reset_dimensions()
                rows = _non_empty_rows(sheet.iter_rows(values_only=True))
                if not rows:
                    continue
                header, *data = rows
                columns = [[row[index] for row in data] for index in range(len(header))]
                tables.append(read_table(header, columns, name=sheet.title))
                texts.append(_to_csv(rows))
        finally:
            workbook.close()

        content = "\f".join(texts)
        return RawDocument(
            content=content,
            metadata={
                "source": filename,
                "file_type": ".xlsx",
                "char_count": len(content),
                "table_count": len(tables),
            },
            schema={"tables": [table_schema(table) for table in tables]},
            tables=tables,
        )


def _non_empty_rows(sheet_rows: Iterable[tuple[Any, ...]]) -> list[list[Any]]:
    """The rows holding any value, all equally long; error cells (`#N/A`) become blank."""
    rows = []
    for cells in sheet_rows:
        row = [None if is_blank(cell) or cell in ERROR_CODES else cell for cell in cells]
        while row and row[-1] is None:
            row.pop()
        if row:
            rows.append(row)
    width = max(map(len, rows), default=0)
    return [row + [None] * (width - len(row)) for row in rows]


def _to_csv(rows: list[list[Any]]) -> str:
    buffer = io.StringIO()
    csv.writer(buffer, lineterminator="\n").writerows(rows)
    return buffer.getvalue()
