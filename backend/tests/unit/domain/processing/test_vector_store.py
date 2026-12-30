"""`IVectorStore` stays narrow, and a search can't be expressed without a tenant."""

from __future__ import annotations

import pytest

from app.domain.processing import ChunkFilter, ChunkKind, IVectorStore


def test_interface_cannot_be_instantiated() -> None:
    with pytest.raises(TypeError):
        IVectorStore()  # type: ignore[abstract]


def test_interface_exposes_only_upsert_search_delete_and_list_documents() -> None:
    assert IVectorStore.__abstractmethods__ == {"upsert", "search", "delete", "list_documents"}


def test_filter_requires_an_org_id() -> None:
    with pytest.raises(TypeError):
        ChunkFilter()  # type: ignore[call-arg]
    with pytest.raises(ValueError, match="org_id"):
        ChunkFilter(org_id="")


def test_a_filter_leaves_out_spreadsheet_rows_unless_told_otherwise() -> None:
    assert ChunkFilter(org_id="org-1").kind is ChunkKind.TEXT
