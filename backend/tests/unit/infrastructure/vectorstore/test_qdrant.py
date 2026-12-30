"""`QdrantVectorStore` over a mocked HTTP transport.

Covers what a healthy live server can't show: request shape, batching, races
and error translation. Real behaviour is covered by
`tests/integration/vectorstore/test_qdrant_vector_store.py`.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from uuid import uuid4

import httpx
import pytest
from qdrant_client import AsyncQdrantClient

from app.domain.processing import (
    ChunkFilter,
    DocumentChunk,
    VectorDimensionMismatchError,
    VectorStoreError,
)
from app.infrastructure.vectorstore.qdrant import QdrantVectorStore

_POINTS = "/collections/test/points"


def _store(handler: Callable[[httpx.Request], httpx.Response]) -> QdrantVectorStore:
    client = AsyncQdrantClient(url="http://qdrant.test", transport=httpx.MockTransport(handler))
    return QdrantVectorStore(client, collection="test")


def _unreachable(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"Unexpected request: {request.method} {request.url}")


def _collection_info(size: int) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "result": {
                "status": "green",
                "optimizer_status": "ok",
                "points_count": 0,
                "segments_count": 1,
                "config": {
                    "params": {"vectors": {"size": size, "distance": "Cosine"}},
                    "hnsw_config": {
                        "m": 16,
                        "ef_construct": 100,
                        "full_scan_threshold": 10000,
                    },
                    "optimizer_config": {
                        "deleted_threshold": 0.2,
                        "vacuum_min_vector_number": 1000,
                        "default_segment_number": 0,
                        "flush_interval_sec": 5,
                    },
                    "wal_config": {"wal_capacity_mb": 32, "wal_segments_ahead": 0},
                },
                "payload_schema": {},
            }
        },
    )


def _completed() -> httpx.Response:
    return httpx.Response(200, json={"result": {"operation_id": 1, "status": "completed"}})


def _chunks(count: int) -> list[DocumentChunk]:
    document_id = uuid4()
    return [DocumentChunk(document_id, "org-1", i, f"text {i}", "a.txt") for i in range(count)]


@pytest.mark.asyncio
async def test_upsert_rejects_a_chunk_vector_count_mismatch() -> None:
    with pytest.raises(ValueError, match="2 chunks but 1 vectors"):
        await _store(_unreachable).upsert(_chunks(2), [[1.0]])


@pytest.mark.asyncio
async def test_upsert_of_nothing_sends_no_request() -> None:
    await _store(_unreachable).upsert([], [])


@pytest.mark.asyncio
async def test_upsert_splits_points_into_batches() -> None:
    batch_sizes: list[int] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return _collection_info(size=2)
        assert request.url.path == _POINTS
        batch_sizes.append(len(json.loads(request.content)["points"]))
        return _completed()

    await _store(_handler).upsert(_chunks(600), [[1.0, 0.0]] * 600)

    assert batch_sizes == [256, 256, 88]


@pytest.mark.asyncio
async def test_one_bad_vector_means_nothing_is_written() -> None:
    def _handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET", "no points may be sent"
        return _collection_info(size=2)

    with pytest.raises(VectorDimensionMismatchError):
        await _store(_handler).upsert(_chunks(2), [[1.0, 0.0], [1.0]])


@pytest.mark.asyncio
async def test_losing_the_collection_creation_race_uses_the_winners_collection() -> None:
    created_elsewhere = False
    upserted = False

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal created_elsewhere, upserted
        if request.method == "GET":
            return _collection_info(size=2) if created_elsewhere else httpx.Response(404)
        if request.url.path == "/collections/test":
            created_elsewhere = True
            return httpx.Response(409)
        assert request.url.path == _POINTS
        upserted = True
        return _completed()

    await _store(_handler).upsert(_chunks(1), [[1.0, 0.0]])

    assert upserted


@pytest.mark.asyncio
async def test_search_and_delete_always_send_the_org_condition() -> None:
    filters_sent: list[dict[str, object]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        filters_sent.append(json.loads(request.content)["filter"])
        if request.url.path.endswith("/query"):
            return httpx.Response(200, json={"result": {"points": []}})
        return _completed()

    store = _store(_handler)
    doc_id = uuid4()
    org_condition = {"key": "org_id", "match": {"value": "org-1"}}
    doc_condition = {"key": "doc_id", "match": {"value": str(doc_id)}}

    await store.search([1.0], 1, ChunkFilter(org_id="org-1"))
    await store.delete(doc_id, org_id="org-1")

    assert [sent["must"] for sent in filters_sent] == [
        [org_condition],
        [org_condition, doc_condition],
    ]
    # A search leaves out spreadsheet rows; a delete must not.
    is_row = {"key": "kind", "match": {"value": "table_row"}}
    assert [sent.get("must_not") for sent in filters_sent] == [[is_row], None]


@pytest.mark.asyncio
async def test_list_documents_reads_every_page_of_one_org() -> None:
    first, second = uuid4(), uuid4()
    requests: list[dict[str, object]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        doc_id, source, following = (
            (first, "a.txt", 7) if len(requests) == 1 else (second, "b.txt", None)
        )
        point = {"id": 1, "payload": {"doc_id": str(doc_id), "source": source}}
        return httpx.Response(
            200, json={"result": {"points": [point], "next_page_offset": following}}
        )

    documents = await _store(_handler).list_documents("org-1")

    assert documents == {first: "a.txt", second: "b.txt"}
    assert [sent.get("offset") for sent in requests] == [None, 7]
    for sent in requests:
        assert sent["filter"] == {"must": [{"key": "org_id", "match": {"value": "org-1"}}]}


@pytest.mark.asyncio
async def test_top_k_below_one_is_rejected() -> None:
    with pytest.raises(ValueError, match="top_k"):
        await _store(_unreachable).search([1.0], 0, ChunkFilter(org_id="org-1"))


@pytest.mark.asyncio
async def test_error_response_is_translated_without_its_body() -> None:
    store = _store(lambda _request: httpx.Response(500, text="tenant-secret"))

    with pytest.raises(VectorStoreError, match="status=500") as caught:
        await store.search([1.0], 1, ChunkFilter(org_id="org-1"))

    assert "tenant-secret" not in str(caught.value)
    assert caught.value.__context__ is None


@pytest.mark.asyncio
async def test_connection_failure_is_translated() -> None:
    def _handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    store = _store(_handler)

    with pytest.raises(VectorStoreError, match="ConnectError"):
        await store.upsert(_chunks(1), [[1.0]])
    with pytest.raises(VectorStoreError, match="ConnectError"):
        await store.delete(uuid4(), org_id="org-1")
