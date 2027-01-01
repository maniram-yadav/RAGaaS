"""`AzureBlobStorage` against Azurite: what the shared contract doesn't cover."""

from __future__ import annotations

import asyncio
import threading
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import BlobServiceClient

from app.core.config import ConfigService
from app.core.settings import Settings
from app.core.storage_factory import StorageFactory
from app.domain.storage.errors import StorageObjectNotFoundError
from app.infrastructure.storage.azure import AzureBlobStorage
from tests.integration.storage.conftest import AZURE_ACCOUNT, BUCKET, OTHER_BUCKET


@pytest.fixture
def storage(azure_client: BlobServiceClient) -> AzureBlobStorage:
    return AzureBlobStorage(BUCKET, lambda: azure_client)


def _names(client: BlobServiceClient, container: str = BUCKET) -> list[str]:
    return [blob.name for blob in client.get_container_client(container).list_blobs()]


def _expiry(url: str) -> datetime:
    (expiry,) = parse_qs(urlsplit(url).query)["se"]
    return datetime.fromisoformat(expiry)


async def test_the_blob_is_in_the_container_until_it_is_deleted(
    storage: AzureBlobStorage, azure_client: BlobServiceClient
) -> None:
    uri = await storage.save("report.pdf", b"content")

    (name,) = _names(azure_client)
    assert uri == f"azure://{AZURE_ACCOUNT}/{BUCKET}/{name}"
    assert name.endswith("_report.pdf")

    await storage.delete(uri)
    assert _names(azure_client) == []


async def test_a_blob_with_snapshots_can_be_deleted(
    storage: AzureBlobStorage, azure_client: BlobServiceClient
) -> None:
    uri = await storage.save("a.txt", b"content")
    (name,) = _names(azure_client)
    azure_client.get_blob_client(BUCKET, name).create_snapshot()

    await storage.delete(uri)

    container = azure_client.get_container_client(BUCKET)
    assert list(container.list_blobs(include=["snapshots"])) == []


async def test_a_presigned_url_downloads_the_content_without_credentials(
    storage: AzureBlobStorage,
) -> None:
    """Azurite checks the signature, so this proves that it is right."""
    uri = await storage.save("Q1 100% #1 données?.txt", b"signed content")
    other = await storage.get_presigned_url(await storage.save("other.txt", b"other"))

    url = await storage.get_presigned_url(uri, expires_in_seconds=120)

    path = url.partition("?")[0]
    async with httpx.AsyncClient() as client:
        response = await client.get(url)
        unsigned = await client.get(path)
        signed_for_another_blob = await client.get(f"{path}?{other.partition('?')[2]}")
        overwritten = await client.put(url, content=b"x", headers={"x-ms-blob-type": "BlockBlob"})
    assert (response.status_code, response.content) == (200, b"signed content")
    assert unsigned.is_client_error
    assert signed_for_another_blob.status_code == 403
    assert overwritten.status_code == 403
    assert await storage.read(uri) == b"signed content"


async def test_a_presigned_url_expires(storage: AzureBlobStorage) -> None:
    uri = await storage.save("a.txt", b"x")

    url = await storage.get_presigned_url(uri, expires_in_seconds=-60)

    async with httpx.AsyncClient() as client:
        assert (await client.get(url)).status_code == 403


async def test_a_presigned_url_is_valid_for_an_hour_by_default(storage: AzureBlobStorage) -> None:
    uri = await storage.save("a.txt", b"x")
    before = datetime.now(UTC).replace(microsecond=0)

    expiry = _expiry(await storage.get_presigned_url(uri))

    assert before <= expiry - timedelta(hours=1) <= datetime.now(UTC)


async def test_blobs_stay_reachable_after_another_container_is_configured(
    storage: AzureBlobStorage, azure_client: BlobServiceClient
) -> None:
    uri = await storage.save("old.txt", b"old")
    reconfigured = AzureBlobStorage(OTHER_BUCKET, lambda: azure_client)

    new = await reconfigured.save("new.txt", b"new")
    assert new.startswith(f"azure://{AZURE_ACCOUNT}/{OTHER_BUCKET}/")
    assert await reconfigured.read(uri) == b"old"
    await reconfigured.delete(uri)
    assert _names(azure_client) == []


async def test_a_missing_container(azure_client: BlobServiceClient) -> None:
    """Nothing is stored in it, but saving to it is a configuration error."""
    storage = AzureBlobStorage("no-such-container", lambda: azure_client)

    for operation in (storage.read, storage.delete, storage.get_presigned_url):
        with pytest.raises(StorageObjectNotFoundError):
            await operation(f"azure://{AZURE_ACCOUNT}/no-such-container/name")
    with pytest.raises(ResourceNotFoundError, match="ContainerNotFound"):
        await storage.save("a.txt", b"x")


async def test_the_factory_builds_it_from_the_configuration(
    azure_client: BlobServiceClient,
) -> None:
    """From the setting to the container, with the connection string of the env layer."""
    settings = Settings(_env_file=None, storage_active="azure", azure_storage_container=BUCKET)

    storage = await StorageFactory(ConfigService(None, settings)).get_storage_service()
    uri = await storage.save("a.txt", b"configured")

    assert isinstance(storage, AzureBlobStorage)
    assert await storage.read(uri) == b"configured"
    (name,) = _names(azure_client)
    assert uri == f"azure://{AZURE_ACCOUNT}/{BUCKET}/{name}"


async def test_the_event_loop_keeps_running_during_every_call(
    azure_client: BlobServiceClient,
) -> None:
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
        return azure_client

    storage = AzureBlobStorage(BUCKET, client_after_the_loop_ran)
    uri = await storage.save("a.txt", b"x")
    await storage.read(uri)
    await storage.get_presigned_url(uri)
    await storage.delete(uri)

    assert waits == 4
