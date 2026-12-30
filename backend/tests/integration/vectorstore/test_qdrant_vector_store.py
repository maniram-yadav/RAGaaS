"""`QdrantVectorStore` against a live Qdrant (STORY-017 acceptance criteria)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from uuid import UUID, uuid4

import pytest

from app.core.config import ConfigService
from app.core.settings import Settings
from app.core.vector_store_factory import VectorStoreFactory
from app.domain.processing import (
    ChunkFilter,
    ChunkKind,
    DocumentChunk,
    ScoredChunk,
    TableRowRef,
    VectorDimensionMismatchError,
)
from app.infrastructure.vectorstore import qdrant
from app.infrastructure.vectorstore.qdrant import QdrantVectorStore

ORG = "org-1"
X = [1.0, 0.0, 0.0]
NEAR_X = [0.9, 0.1, 0.0]
Y = [0.0, 1.0, 0.0]


def _chunk(
    document_id: UUID,
    index: int = 0,
    *,
    org_id: str = ORG,
    source: str = "report.pdf",
    page: int | None = None,
) -> DocumentChunk:
    return DocumentChunk(document_id, org_id, index, f"content {index}", source, page)


def _found(results: list[ScoredChunk]) -> list[DocumentChunk]:
    return [result.chunk for result in results]


async def test_upsert_then_search_round_trip(store: QdrantVectorStore) -> None:
    document_id = uuid4()
    exact, near, far = (_chunk(document_id, i, page=i + 1) for i in range(3))
    await store.upsert([far, exact, near], [Y, X, NEAR_X])

    results = await store.search(X, top_k=2, filters=ChunkFilter(org_id=ORG))

    # Equality covers every field: document_id, org_id, index, content, source, page.
    assert _found(results) == [exact, near]
    assert [chunk.id for chunk in _found(results)] == [exact.id, near.id]
    assert results[0].score == pytest.approx(1.0)
    assert results[0].score > results[1].score


async def test_page_is_optional(store: QdrantVectorStore) -> None:
    chunk = _chunk(uuid4(), source="notes.txt", page=None)
    await store.upsert([chunk], [X])

    assert _found(await store.search(X, 1, ChunkFilter(org_id=ORG))) == [chunk]


async def test_every_metadata_field_is_filterable(store: QdrantVectorStore) -> None:
    doc_a, doc_b = uuid4(), uuid4()
    a1 = _chunk(doc_a, 0, source="a.pdf", page=1)
    a2 = _chunk(doc_a, 1, source="a.pdf", page=2)
    b1 = _chunk(doc_b, 0, source="b.pdf", page=1)
    await store.upsert([a1, a2, b1], [X, X, X])

    async def _search(**conditions: object) -> set[DocumentChunk]:
        filters = ChunkFilter(org_id=ORG, **conditions)  # type: ignore[arg-type]
        return set(_found(await store.search(X, 10, filters)))

    assert await _search() == {a1, a2, b1}
    assert await _search(doc_id=doc_a) == {a1, a2}
    assert await _search(chunk_id=a2.id) == {a2}
    assert await _search(source="b.pdf") == {b1}
    assert await _search(page=1) == {a1, b1}
    assert await _search(source="a.pdf", page=1) == {a1}


async def test_search_never_returns_another_orgs_chunks(store: QdrantVectorStore) -> None:
    mine = _chunk(uuid4(), org_id="org-1")
    theirs = _chunk(uuid4(), org_id="org-2")
    await store.upsert([mine, theirs], [Y, X])

    # Theirs is the closer match, and top_k leaves room for both.
    assert _found(await store.search(X, 10, ChunkFilter(org_id="org-1"))) == [mine]
    # Naming the other org's document explicitly doesn't help either.
    for filters in (
        ChunkFilter(org_id="org-1", doc_id=theirs.document_id),
        ChunkFilter(org_id="org-1", chunk_id=theirs.id),
        ChunkFilter(org_id="org-3"),
    ):
        assert await store.search(X, 10, filters) == []


async def test_delete_removes_only_that_document(store: QdrantVectorStore) -> None:
    doc_a, doc_b = uuid4(), uuid4()
    kept = _chunk(doc_b)
    await store.upsert([_chunk(doc_a, 0), _chunk(doc_a, 1), kept], [X, X, X])

    await store.delete(doc_a, org_id=ORG)

    assert _found(await store.search(X, 10, ChunkFilter(org_id=ORG))) == [kept]


async def test_delete_cannot_touch_another_orgs_document(store: QdrantVectorStore) -> None:
    theirs = _chunk(uuid4(), org_id="org-2")
    await store.upsert([theirs], [X])

    await store.delete(theirs.document_id, org_id="org-1")

    assert _found(await store.search(X, 10, ChunkFilter(org_id="org-2"))) == [theirs]


async def test_list_documents_is_scoped_to_the_org(store: QdrantVectorStore) -> None:
    assert await store.list_documents(ORG) == {}
    doc_a, doc_b, theirs = uuid4(), uuid4(), uuid4()
    chunks = [
        _chunk(doc_a, 0, source="a.pdf"),
        _chunk(doc_a, 1, source="a.pdf"),
        _chunk(doc_b, source="b.pdf"),
        _chunk(theirs, org_id="org-2"),
    ]
    await store.upsert(chunks, [X] * len(chunks))

    assert await store.list_documents(ORG) == {doc_a: "a.pdf", doc_b: "b.pdf"}


async def test_upserting_a_chunk_again_overwrites_it(store: QdrantVectorStore) -> None:
    document_id = uuid4()
    await store.upsert([_chunk(document_id, source="old.pdf")], [X])
    updated = _chunk(document_id, source="new.pdf")

    await store.upsert([updated], [X])

    assert _found(await store.search(X, 10, ChunkFilter(org_id=ORG))) == [updated]


async def test_spreadsheet_rows_are_only_found_when_asked_for(store: QdrantVectorStore) -> None:
    passage = _chunk(uuid4())
    book, csv = uuid4(), uuid4()
    sales, costs, unnamed = (
        DocumentChunk(document_id, ORG, index, "a row", "a.xlsx", row=TableRowRef(table, 7))
        for document_id, index, table in ((book, 0, "Sales"), (book, 1, "Costs"), (csv, 0, None))
    )
    # The passage is the worst match, and is stored as before there were rows.
    await store.upsert([passage, sales, costs, unnamed], [Y, X, X, X])

    async def _search(**conditions: object) -> set[DocumentChunk]:
        filters = ChunkFilter(org_id=ORG, **conditions)  # type: ignore[arg-type]
        return set(_found(await store.search(X, 10, filters)))

    rows = ChunkKind.TABLE_ROW
    assert await _search() == {passage}
    assert await _search(kind=None) == {passage, sales, costs, unnamed}
    assert await _search(kind=rows) == {sales, costs, unnamed}
    assert await _search(kind=rows, doc_id=book, table_name="Costs") == {costs}
    assert await _search(kind=rows, doc_id=csv) == {unnamed}
    assert await store.search(X, 10, ChunkFilter(org_id="org-2", kind=None)) == []


async def test_spreadsheet_rows_are_listed_and_deleted_like_other_chunks(
    store: QdrantVectorStore,
) -> None:
    document_id = uuid4()
    row = DocumentChunk(document_id, ORG, 0, "a row", "a.csv", row=TableRowRef(None, 0))
    await store.upsert([row], [X])
    assert await store.list_documents(ORG) == {document_id: "a.csv"}

    await store.delete(document_id, org_id=ORG)

    assert await store.search(X, 10, ChunkFilter(org_id=ORG, kind=None)) == []


async def test_dimension_mismatch_is_a_clear_error(store: QdrantVectorStore) -> None:
    await store.upsert([_chunk(uuid4())], [X])

    with pytest.raises(VectorDimensionMismatchError, match="re-embedded") as on_upsert:
        await store.upsert([_chunk(uuid4())], [[1.0, 0.0]])
    with pytest.raises(VectorDimensionMismatchError) as on_search:
        await store.search([1.0, 0.0], 1, ChunkFilter(org_id=ORG))

    for caught in (on_upsert, on_search):
        assert (caught.value.expected, caught.value.actual) == (3, 2)


async def test_search_and_delete_before_anything_is_stored(store: QdrantVectorStore) -> None:
    assert await store.search(X, 1, ChunkFilter(org_id=ORG)) == []
    await store.delete(uuid4(), org_id=ORG)


@pytest.fixture
async def _settings_point_at_qdrant(
    qdrant_url: str, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[None]:
    settings = Settings(_env_file=None, qdrant_url=qdrant_url, qdrant_api_key="")
    monkeypatch.setattr(qdrant, "get_settings", lambda: settings)
    qdrant.get_qdrant_client.cache_clear()
    yield
    await qdrant.get_qdrant_client().close()
    qdrant.get_qdrant_client.cache_clear()


async def test_factory_built_store_round_trips(_settings_point_at_qdrant: None) -> None:
    config = ConfigService(
        collection=None, settings=Settings(_env_file=None, vectorstore_active="qdrant")
    )
    store = await VectorStoreFactory(config).get()
    chunk = _chunk(uuid4())

    await store.upsert([chunk], [X])

    assert _found(await store.search(X, 1, ChunkFilter(org_id=ORG))) == [chunk]
