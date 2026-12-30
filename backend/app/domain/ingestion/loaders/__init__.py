"""Document loaders (Strategy) + `LoaderFactory` (STORY-011, plan §4.1).

`BaseLoader`/`RawDocument` (`base.py`) define the shared contract; each
concrete file-type loader — `TextLoader`/`PdfLoader`/`DocxLoader`
(STORY-011/012/013), `ExcelLoader`/`CsvLoader` (STORY-026) — is a
`BaseLoader` subclass registered in `LoaderFactory`'s extension map
(`factory.py`).
"""

from app.domain.ingestion.loaders.base import BaseLoader, RawDocument
from app.domain.ingestion.loaders.csv_loader import CsvLoader
from app.domain.ingestion.loaders.docx_loader import DocxLoader
from app.domain.ingestion.loaders.excel_loader import ExcelLoader
from app.domain.ingestion.loaders.factory import LoaderFactory
from app.domain.ingestion.loaders.pdf_loader import PdfLoader
from app.domain.ingestion.loaders.tabular import TabularTable
from app.domain.ingestion.loaders.text_loader import TextLoader

__all__ = [
    "BaseLoader",
    "CsvLoader",
    "DocxLoader",
    "ExcelLoader",
    "LoaderFactory",
    "PdfLoader",
    "RawDocument",
    "TabularTable",
    "TextLoader",
]
