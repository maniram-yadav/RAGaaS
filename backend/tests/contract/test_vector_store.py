"""The contract of `IVectorStore`."""

from __future__ import annotations

from abc import ABC, abstractmethod
from uuid import UUID, uuid4

import pytest
from qdrant_client import AsyncQdrantClient

from app.domain.processing import (
    ChunkFilter,
    ChunkKind,
    DocumentChunk,
    IVectorStore,
    ScoredChunk,
    TableRowRef,
    VectorDimensionMismatchError,
    VectorStoreError,
)
from app.infrastructure.vectorstore.qdrant import QdrantVectorStore
from tests.contract.framework import Contract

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


class VectorStoreContract(Contract, ABC):
    interface = IVectorStore

    @pytest.fixture
    @abstractmethod
    def subject(self) -> IVectorStore:
        """An empty store."""

    @pytest.fixture
    @abstractmethod
    def unreachable(self) -> IVectorStore:
        """A store whose server doesn't answer."""

    async def test_upsert_then_search_round_trip(self, subject: IVectorStore) -> None:
        document_id = uuid4()
        exact, near, far = (_chunk(document_id, i, page=i + 1) for i in range(3))
        await subject.upsert([far, exact, near], [Y, X, NEAR_X])

        results = await subject.search(X, top_k=2, filters=ChunkFilter(org_id=ORG))

        # Equality covers every field: document_id, org_id, index, content, source, page.
        assert _found(results) == [exact, near]
        assert [chunk.id for chunk in _found(results)] == [exact.id, near.id]
        assert results[0].score > results[1].score

    async def test_page_is_optional(self, subject: IVectorStore) -> None:
        chunk = _chunk(uuid4(), source="notes.txt", page=None)
        await subject.upsert([chunk], [X])

        assert _found(await subject.search(X, 1, ChunkFilter(org_id=ORG))) == [chunk]

    async def test_every_metadata_field_is_filterable(self, subject: IVectorStore) -> None:
        doc_a, doc_b = uuid4(), uuid4()
        a1 = _chunk(doc_a, 0, source="a.pdf", page=1)
        a2 = _chunk(doc_a, 1, source="a.pdf", page=2)
        b1 = _chunk(doc_b, 0, source="b.pdf", page=1)
        await subject.upsert([a1, a2, b1], [X, X, X])

        async def _search(**conditions: object) -> set[DocumentChunk]:
            filters = ChunkFilter(org_id=ORG, **conditions)  # type: ignore[arg-type]
            return set(_found(await subject.search(X, 10, filters)))

        assert await _search() == {a1, a2, b1}
        assert await _search(doc_id=doc_a) == {a1, a2}
        assert await _search(chunk_id=a2.id) == {a2}
        assert await _search(source="b.pdf") == {b1}
        assert await _search(page=1) == {a1, b1}
        assert await _search(source="a.pdf", page=1) == {a1}

    async def test_search_never_returns_another_orgs_chunks(self, subject: IVectorStore) -> None:
        mine = _chunk(uuid4(), org_id="org-1")
        theirs = _chunk(uuid4(), org_id="org-2")
        await subject.upsert([mine, theirs], [Y, X])

        # Theirs is the closer match, and top_k leaves room for both.
        assert _found(await subject.search(X, 10, ChunkFilter(org_id="org-1"))) == [mine]
        # Naming the other org's document explicitly doesn't help either.
        for filters in (
            ChunkFilter(org_id="org-1", doc_id=theirs.document_id),
            ChunkFilter(org_id="org-1", chunk_id=theirs.id),
            ChunkFilter(org_id="org-3"),
        ):
            assert await subject.search(X, 10, filters) == []

    async def test_delete_removes_only_that_document(self, subject: IVectorStore) -> None:
        doc_a, doc_b = uuid4(), uuid4()
        kept = _chunk(doc_b)
        await subject.upsert([_chunk(doc_a, 0), _chunk(doc_a, 1), kept], [X, X, X])

        await subject.delete(doc_a, org_id=ORG)

        assert _found(await subject.search(X, 10, ChunkFilter(org_id=ORG))) == [kept]

    async def test_delete_cannot_touch_another_orgs_document(self, subject: IVectorStore) -> None:
        theirs = _chunk(uuid4(), org_id="org-2")
        await subject.upsert([theirs], [X])

        await subject.delete(theirs.document_id, org_id="org-1")

        assert _found(await subject.search(X, 10, ChunkFilter(org_id="org-2"))) == [theirs]

    async def test_list_documents_is_scoped_to_the_org(self, subject: IVectorStore) -> None:
        assert await subject.list_documents(ORG) == {}
        doc_a, doc_b, theirs = uuid4(), uuid4(), uuid4()
        chunks = [
            _chunk(doc_a, 0, source="a.pdf"),
            _chunk(doc_a, 1, source="a.pdf"),
            _chunk(doc_b, source="b.pdf"),
            _chunk(theirs, org_id="org-2"),
        ]
        await subject.upsert(chunks, [X] * len(chunks))

        assert await subject.list_documents(ORG) == {doc_a: "a.pdf", doc_b: "b.pdf"}

    async def test_upserting_a_chunk_again_overwrites_it(self, subject: IVectorStore) -> None:
        document_id = uuid4()
        await subject.upsert([_chunk(document_id, source="old.pdf")], [X])
        updated = _chunk(document_id, source="new.pdf")

        await subject.upsert([updated], [X])

        assert _found(await subject.search(X, 10, ChunkFilter(org_id=ORG))) == [updated]

    async def test_spreadsheet_rows_are_only_found_when_asked_for(
        self, subject: IVectorStore
    ) -> None:
        passage = _chunk(uuid4())
        book, csv = uuid4(), uuid4()
        sales, costs, unnamed = (
            DocumentChunk(document_id, ORG, index, "a row", "a.xlsx", row=TableRowRef(table, 7))
            for document_id, index, table in (
                (book, 0, "Sales"),
                (book, 1, "Costs"),
                (csv, 0, None),
            )
        )
        # The passage is the worst match, and is stored as before there were rows.
        await subject.upsert([passage, sales, costs, unnamed], [Y, X, X, X])

        async def _search(**conditions: object) -> set[DocumentChunk]:
            filters = ChunkFilter(org_id=ORG, **conditions)  # type: ignore[arg-type]
            return set(_found(await subject.search(X, 10, filters)))

        rows = ChunkKind.TABLE_ROW
        assert await _search() == {passage}
        assert await _search(kind=None) == {passage, sales, costs, unnamed}
        assert await _search(kind=rows) == {sales, costs, unnamed}
        assert await _search(kind=rows, doc_id=book, table_name="Costs") == {costs}
        assert await _search(kind=rows, doc_id=csv) == {unnamed}
        assert await subject.search(X, 10, ChunkFilter(org_id="org-2", kind=None)) == []

    async def test_spreadsheet_rows_are_listed_and_deleted_like_other_chunks(
        self, subject: IVectorStore
    ) -> None:
        document_id = uuid4()
        row = DocumentChunk(document_id, ORG, 0, "a row", "a.csv", row=TableRowRef(None, 0))
        await subject.upsert([row], [X])
        assert await subject.list_documents(ORG) == {document_id: "a.csv"}

        await subject.delete(document_id, org_id=ORG)

        assert await subject.search(X, 10, ChunkFilter(org_id=ORG, kind=None)) == []

    async def test_dimension_mismatch_is_a_clear_error(self, subject: IVectorStore) -> None:
        await subject.upsert([_chunk(uuid4())], [X])

        with pytest.raises(VectorDimensionMismatchError, match="re-embedded") as on_upsert:
            await subject.upsert([_chunk(uuid4())], [[1.0, 0.0]])
        with pytest.raises(VectorDimensionMismatchError) as on_search:
            await subject.search([1.0, 0.0], 1, ChunkFilter(org_id=ORG))

        for caught in (on_upsert, on_search):
            assert (caught.value.expected, caught.value.actual) == (3, 2)

    async def test_search_and_delete_before_anything_is_stored(self, subject: IVectorStore) -> None:
        assert await subject.search(X, 1, ChunkFilter(org_id=ORG)) == []
        await subject.delete(uuid4(), org_id=ORG)

    async def test_input_that_makes_no_sense_is_refused(self, subject: IVectorStore) -> None:
        with pytest.raises(ValueError):
            await subject.upsert([_chunk(uuid4())], [X, Y])
        for top_k in (0, -1):
            with pytest.raises(ValueError):
                await subject.search(X, top_k, ChunkFilter(org_id=ORG))

    async def test_failures_are_errors_of_the_interface(self, unreachable: IVectorStore) -> None:
        for call in (
            unreachable.upsert([_chunk(uuid4())], [X]),
            unreachable.search(X, 1, ChunkFilter(org_id=ORG)),
            unreachable.delete(uuid4(), ORG),
            unreachable.list_documents(ORG),
        ):
            with pytest.raises(VectorStoreError):
                await call


class TestQdrantVectorStore(VectorStoreContract):
    implementation = QdrantVectorStore

    @pytest.fixture
    def subject(self, store: QdrantVectorStore) -> IVectorStore:
        return store

    @pytest.fixture
    def unreachable(self) -> IVectorStore:
        return QdrantVectorStore(AsyncQdrantClient(url="http://127.0.0.1:1"))
