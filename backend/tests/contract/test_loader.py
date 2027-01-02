"""The contract of `BaseLoader`."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import ClassVar

import pytest

from app.domain.ingestion.loaders import (
    BaseLoader,
    CsvLoader,
    DocxLoader,
    ExcelLoader,
    LoaderFactory,
    PdfLoader,
    RawDocument,
    TextLoader,
)
from tests.contract.framework import Contract

_FIXTURES = Path(__file__).parents[1] / "unit/domain/ingestion/loaders/fixtures"


class LoaderContract(Contract):
    interface = BaseLoader
    #: The file it loads. There is a `sample` of every type among the fixtures.
    file_type: ClassVar[str]
    #: Texts of that file, in their order.
    texts: ClassVar[list[str]]

    @pytest.fixture
    def subject(self) -> BaseLoader:
        """The factory's, so a loader that isn't used for its file type fails."""
        return LoaderFactory.get_loader(self.file_type)

    def _load(self, loader: BaseLoader, filename: str = "sample") -> RawDocument:
        content = (_FIXTURES / f"sample{self.file_type}").read_bytes()
        return loader.load(io.BytesIO(content), filename=filename)

    def test_extracts_the_text_in_its_order(self, subject: BaseLoader) -> None:
        content = self._load(subject).content

        positions = [content.find(text) for text in self.texts]
        assert -1 not in positions
        assert positions == sorted(positions)

    def test_names_the_source_as_given_and_the_type_of_the_loader(
        self, subject: BaseLoader
    ) -> None:
        metadata = self._load(subject, filename="Q3 Ergebnis – Köln.DAT").metadata

        assert metadata["source"] == "Q3 Ergebnis – Köln.DAT"
        assert metadata["file_type"] == self.file_type

    def test_tables_are_described_by_the_schema_or_both_are_missing(
        self, subject: BaseLoader
    ) -> None:
        document = self._load(subject)

        if document.schema is None:
            assert document.tables is None
            return
        json.dumps(document.schema, allow_nan=False)
        assert document.tables
        assert [
            (table.name, table.row_count, list(table.columns)) for table in document.tables
        ] == [
            (table["name"], table["row_count"], [column["name"] for column in table["columns"]])
            for table in document.schema["tables"]
        ]

    def test_a_loader_can_be_used_again(self, subject: BaseLoader) -> None:
        first, second = self._load(subject), self._load(subject)

        assert first.content == second.content
        assert first.metadata == second.metadata
        assert first.metadata is not second.metadata


class TestTextLoader(LoaderContract):
    implementation = TextLoader
    file_type = ".txt"
    texts = ["Hello, RAGaaS!", "used by TextLoader's unit tests."]


class TestPdfLoader(LoaderContract):
    implementation = PdfLoader
    file_type = ".pdf"
    texts = ["Page one content.", "Page two content."]


class TestDocxLoader(LoaderContract):
    implementation = DocxLoader
    file_type = ".docx"
    texts = ["First paragraph content.", "Second paragraph content.", "Third paragraph content."]


class TestExcelLoader(LoaderContract):
    implementation = ExcelLoader
    file_type = ".xlsx"
    texts = ["product,units,price", "Desk", "Chair", "Boston"]


class TestCsvLoader(LoaderContract):
    implementation = CsvLoader
    file_type = ".csv"
    texts = ["product,units,price", "Desk,10", "Lamp, small", "60601"]
