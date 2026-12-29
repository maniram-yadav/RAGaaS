"""Unit tests for `BaseProcessingPipeline`/`TextProcessingPipeline` (STORY-015).

Loader fixtures are the ones the loader tests already use.
"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.domain.ingestion.entities import Document
from app.domain.ingestion.errors import UnsupportedFileTypeError
from app.domain.ingestion.loaders import RawDocument
from app.domain.processing import (
    BaseProcessingPipeline,
    ChunkingConfig,
    ChunkingSettings,
    DocumentChunk,
    TextProcessingPipeline,
)
from app.domain.storage.service import IStorageService

FIXTURES_DIR = Path(__file__).parents[1] / "ingestion" / "loaders" / "fixtures"


def _document(filename: str) -> Document:
    return Document(
        org_id="org-1",
        filename=filename,
        file_type=Path(filename).suffix,
        storage_uri=f"fake://{filename}",
        uploaded_by=uuid4(),
    )


def _storage(content: bytes) -> AsyncMock:
    storage = AsyncMock(spec=IStorageService)
    storage.read.return_value = content
    return storage


async def _chunk(
    filename: str, content: bytes, *, size: int, overlap: int
) -> list[DocumentChunk]:
    pipeline = TextProcessingPipeline(
        _storage(content), ChunkingSettings(ChunkingConfig(size, overlap))
    )
    return await pipeline.run(_document(filename))


def _shared_overlap(left: str, right: str) -> int:
    """Length of the longest suffix of `left` that is a prefix of `right`."""
    return next(n for n in range(min(len(left), len(right)), -1, -1) if left.endswith(right[:n]))


# --- Template Method ---------------------------------------------------------


async def test_run_calls_the_steps_in_order_and_hands_each_result_on() -> None:
    calls: list[tuple[str, object]] = []

    class _RecordingPipeline(BaseProcessingPipeline[str]):
        def transform(self, document: Document, raw_document: RawDocument) -> str:
            calls.append(("transform", raw_document.content))
            return "transformed"

        async def load(self, document: Document, transformed: str) -> None:
            calls.append(("load", transformed))

    storage = _storage(b"raw text")
    document = _document("a.txt")

    result = await _RecordingPipeline(storage).run(document)

    storage.read.assert_awaited_once_with(document.storage_uri)
    assert calls == [("transform", "raw text"), ("load", "transformed")]
    assert result == "transformed"


async def test_a_type_without_a_loader_is_rejected() -> None:
    with pytest.raises(UnsupportedFileTypeError):
        await _chunk("sheet.xyz", b"data", size=10, overlap=0)


# --- Chunk size / overlap (acceptance criterion) -----------------------------


async def test_chunk_count_size_and_overlap_are_exact_for_uniform_text() -> None:
    """Text without separators is cut every `size - overlap` characters, so the
    expected chunks can be written down independently of the splitter."""
    text = "".join(chr(ord("a") + i % 26) for i in range(100))

    chunks = await _chunk("a.txt", text.encode(), size=40, overlap=10)

    assert [chunk.content for chunk in chunks] == [text[0:40], text[30:70], text[60:100]]


async def test_word_boundaries_are_kept_within_the_size_and_overlap_limits() -> None:
    words = [f"word{i:03d}" for i in range(60)]

    chunks = await _chunk("a.txt", " ".join(words).encode(), size=50, overlap=20)

    assert len(chunks) > 1
    assert all(len(chunk.content) <= 50 for chunk in chunks)
    assert all(set(chunk.content.split()) <= set(words) for chunk in chunks)
    assert {word for chunk in chunks for word in chunk.content.split()} == set(words)
    for left, right in zip(chunks, chunks[1:], strict=False):
        assert 0 < _shared_overlap(left.content, right.content) <= 20


async def test_zero_overlap_repeats_nothing() -> None:
    chunks = await _chunk("a.txt", b"abcdefghij", size=4, overlap=0)

    assert [chunk.content for chunk in chunks] == ["abcd", "efgh", "ij"]


async def test_chunk_size_is_tunable_per_document_type() -> None:
    settings = ChunkingSettings(
        default=ChunkingConfig(1000, 0), by_file_type={"txt": ChunkingConfig(5, 0)}
    )

    tuned = await TextProcessingPipeline(_storage(b"abcdefghij"), settings).run(_document("a.txt"))
    pdf = (FIXTURES_DIR / "sample.pdf").read_bytes()
    default = await TextProcessingPipeline(_storage(pdf), settings).run(_document("a.pdf"))

    assert [chunk.content for chunk in tuned] == ["abcde", "fghij"]
    assert [chunk.content for chunk in default] == ["Page one content.", "Page two content."]


# --- Real loader fixtures ----------------------------------------------------


@pytest.mark.parametrize("filename", ["sample.txt", "sample.pdf", "sample.docx"])
async def test_every_text_type_is_chunked_within_the_limits(filename: str) -> None:
    content = (FIXTURES_DIR / filename).read_bytes()

    chunks = await _chunk(filename, content, size=20, overlap=5)

    assert len(chunks) > 1
    assert all(0 < len(chunk.content) <= 20 for chunk in chunks)
    assert [chunk.index for chunk in chunks] == list(range(len(chunks)))
    assert {chunk.org_id for chunk in chunks} == {"org-1"}
    assert {chunk.source for chunk in chunks} == {filename}


async def test_docx_paragraphs_fit_one_chunk_when_the_size_allows() -> None:
    content = (FIXTURES_DIR / "sample.docx").read_bytes()

    (chunk,) = await _chunk("sample.docx", content, size=1000, overlap=200)

    assert "First paragraph content." in chunk.content
    assert "Third paragraph content." in chunk.content
    assert chunk.page is None


async def test_pdf_chunks_carry_their_page_number() -> None:
    content = (FIXTURES_DIR / "sample.pdf").read_bytes()

    chunks = await _chunk("sample.pdf", content, size=1000, overlap=200)

    assert [(chunk.page, chunk.content) for chunk in chunks] == [
        (1, "Page one content."),
        (2, "Page two content."),
    ]


def test_page_numbers_survive_a_form_feed_inside_a_page() -> None:
    raw = RawDocument(
        content="one\fmore\ftwo",
        metadata={"pages": [{"page": 1, "char_count": 8}, {"page": 2, "char_count": 3}]},
    )
    pipeline = TextProcessingPipeline(_storage(b""), ChunkingSettings(ChunkingConfig(100, 0)))

    chunks = pipeline.transform(_document("a.pdf"), raw)

    assert [(chunk.page, chunk.content) for chunk in chunks] == [(1, "one\n\nmore"), (2, "two")]


async def test_a_document_without_text_yields_no_chunks() -> None:
    assert await _chunk("blank.txt", b" \n ", size=100, overlap=10) == []
