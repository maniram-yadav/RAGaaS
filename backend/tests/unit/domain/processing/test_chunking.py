"""Unit tests for chunking settings and `DocumentChunk` (STORY-015)."""

from __future__ import annotations

from uuid import uuid4

import pytest

from app.domain.processing import (
    ChunkingConfig,
    ChunkingSettings,
    DocumentChunk,
    InvalidChunkingConfigError,
)


@pytest.mark.parametrize(("size", "overlap"), [(0, 0), (10, 10), (10, 11), (10, -1)])
def test_invalid_size_overlap_pairs_are_rejected(size: int, overlap: int) -> None:
    with pytest.raises(InvalidChunkingConfigError):
        ChunkingConfig(chunk_size=size, chunk_overlap=overlap)


def test_settings_resolve_per_file_type_and_inherit_missing_values() -> None:
    settings = ChunkingSettings.from_section(
        {
            "chunk_size": 1000,
            "chunk_overlap": 200,
            "by_file_type": {
                "pdf": {"chunk_size": 500, "chunk_overlap": 50},
                "docx": {"chunk_size": 800},
            },
        }
    )

    assert settings.for_file_type(".PDF") == ChunkingConfig(500, 50)
    assert settings.for_file_type(".docx") == ChunkingConfig(800, 200)
    assert settings.for_file_type(".txt") == ChunkingConfig(1000, 200)


def test_an_invalid_override_is_rejected() -> None:
    with pytest.raises(InvalidChunkingConfigError):
        ChunkingSettings.from_section(
            {"chunk_size": 1000, "chunk_overlap": 200, "by_file_type": {"pdf": {"chunk_size": 100}}}
        )


def test_chunk_ids_are_stable_per_document_and_index() -> None:
    document_id = uuid4()

    def _chunk(index: int, content: str = "x") -> DocumentChunk:
        return DocumentChunk(document_id, "org-1", index, content, source="a.txt")

    assert _chunk(0).id == _chunk(0, "changed").id
    assert _chunk(0).id != _chunk(1).id
