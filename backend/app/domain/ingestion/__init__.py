"""Ingestion domain: `Document` model/repo, document loaders, LoaderFactory."""

from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.ingestion.errors import DocumentNotFoundError, UnsupportedFileTypeError
from app.domain.ingestion.loaders import (
    BaseLoader,
    CsvLoader,
    DocxLoader,
    ExcelLoader,
    LoaderFactory,
    PdfLoader,
    RawDocument,
    TabularTable,
    TextLoader,
)
from app.domain.ingestion.repository import IDocumentRepository

__all__ = [
    "BaseLoader",
    "CsvLoader",
    "Document",
    "DocumentNotFoundError",
    "DocumentStatus",
    "DocxLoader",
    "ExcelLoader",
    "IDocumentRepository",
    "LoaderFactory",
    "PdfLoader",
    "RawDocument",
    "TabularTable",
    "TextLoader",
    "UnsupportedFileTypeError",
]
