"""`GcsStorage` against a local GCS server: what the shared contract doesn't cover."""

from __future__ import annotations

import asyncio
import threading
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from google.api_core.exceptions import NotFound
from google.cloud.storage import Client

from app.core.config import ConfigService
from app.core.settings import Settings
from app.core.storage_factory import StorageFactory
from app.domain.storage.errors import StorageObjectNotFoundError
from app.infrastructure.storage.gcs import GcsStorage
from tests.integration.storage.conftest import BUCKET, GCS_ACCOUNT, OTHER_BUCKET


@pytest.fixture
def storage(gcs_client: Client) -> GcsStorage:
    return GcsStorage(BUCKET, lambda: gcs_client)


def _names(client: Client, bucket: str = BUCKET) -> list[str]:
    return [blob.name for blob in client.list_blobs(bucket)]


async def test_the_object_is_in_the_bucket_until_it_is_deleted(
    storage: GcsStorage, gcs_client: Client
) -> None:
    uri = await storage.save("report.pdf", b"content")

    (name,) = _names(gcs_client)
    assert uri == f"gs://{BUCKET}/{name}"
    assert name.endswith("_report.pdf")

    await storage.delete(uri)
    assert _names(gcs_client) == []


async def test_a_presigned_url_downloads_the_content(storage: GcsStorage) -> None:
    uri = await storage.save("Q1 100% #1 données?.txt", b"signed content")

    url = await storage.get_presigned_url(uri, expires_in_seconds=120)

    async with httpx.AsyncClient() as client:
        response = await client.get(url)
    assert (response.status_code, response.content) == (200, b"signed content")
    query = parse_qs(urlsplit(url).query)
    assert query["X-Goog-Algorithm"] == ["GOOG4-RSA-SHA256"]
    assert query["X-Goog-Expires"] == ["120"]
    assert query["X-Goog-Credential"][0].startswith(f"{GCS_ACCOUNT}/")
    assert query["X-Goog-Signature"][0]


async def test_a_presigned_url_is_valid_for_an_hour_by_default(storage: GcsStorage) -> None:
    url = await storage.get_presigned_url(await storage.save("a.txt", b"x"))

    assert parse_qs(urlsplit(url).query)["X-Goog-Expires"] == ["3600"]


async def test_objects_stay_reachable_after_another_bucket_is_configured(
    storage: GcsStorage, gcs_client: Client
) -> None:
    uri = await storage.save("old.txt", b"old")
    reconfigured = GcsStorage(OTHER_BUCKET, lambda: gcs_client)

    assert (await reconfigured.save("new.txt", b"new")).startswith(f"gs://{OTHER_BUCKET}/")
    assert await reconfigured.read(uri) == b"old"
    await reconfigured.delete(uri)
    assert _names(gcs_client) == []


async def test_a_missing_bucket(gcs_client: Client) -> None:
    """Nothing is stored in it, but saving to it is a configuration error."""
    storage = GcsStorage("no-such-bucket", lambda: gcs_client)

    for operation in (storage.read, storage.delete, storage.get_presigned_url):
        with pytest.raises(StorageObjectNotFoundError):
            await operation("gs://no-such-bucket/name")
    with pytest.raises(NotFound):
        await storage.save("a.txt", b"x")


async def test_the_factory_builds_it_from_the_configuration(gcs_client: Client) -> None:
    """From the setting to the bucket, with the credentials of the env layer."""
    settings = Settings(_env_file=None, storage_active="gcs", gcs_bucket=BUCKET)

    storage = await StorageFactory(ConfigService(None, settings)).get_storage_service()
    uri = await storage.save("a.txt", b"configured")

    assert isinstance(storage, GcsStorage)
    assert await storage.read(uri) == b"configured"
    assert [f"gs://{BUCKET}/{name}" for name in _names(gcs_client)] == [uri]


async def test_the_event_loop_keeps_running_during_every_call(gcs_client: Client) -> None:
    """Each call waits until the event loop has run something else.

    If one ran on the loop itself, the wait would time out.
    """
    loop = asyncio.get_running_loop()
    waits = 0

    def client_after_the_loop_ran() -> Any:
        nonlocal waits
        waits += 1
        ran = threading.Event()
        loop.call_soon_threadsafe(ran.set)
        assert ran.wait(timeout=5), "the event loop is blocked"
        return gcs_client

    storage = GcsStorage(BUCKET, client_after_the_loop_ran)
    uri = await storage.save("a.txt", b"x")
    await storage.read(uri)
    await storage.get_presigned_url(uri)
    await storage.delete(uri)

    assert waits == 4
