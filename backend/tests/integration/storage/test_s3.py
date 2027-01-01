"""`S3Storage` against a local S3 server: what the shared contract doesn't cover."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Callable
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from botocore.exceptions import ClientError

from app.core.config import ConfigService
from app.core.settings import Settings
from app.core.storage_factory import StorageFactory
from app.domain.storage.errors import StorageObjectNotFoundError
from app.infrastructure.storage.s3 import S3Storage
from tests.integration.storage.conftest import BUCKET, OTHER_BUCKET, REGION


@pytest.fixture
def storage(s3_client_provider: Callable[[], Any]) -> S3Storage:
    return S3Storage(BUCKET, s3_client_provider)


def _keys(admin: Any, bucket: str = BUCKET) -> list[str]:
    return [item["Key"] for item in admin.list_objects_v2(Bucket=bucket).get("Contents", [])]


async def test_the_object_is_in_the_bucket_until_it_is_deleted(
    storage: S3Storage, s3_admin: Any
) -> None:
    uri = await storage.save("report.pdf", b"content")

    (key,) = _keys(s3_admin)
    assert uri == f"s3://{BUCKET}/{key}"
    assert key.endswith("_report.pdf")

    await storage.delete(uri)
    assert _keys(s3_admin) == []


async def test_a_presigned_url_downloads_the_content_without_credentials(
    storage: S3Storage,
) -> None:
    uri = await storage.save("Q1 100% #1 données?.txt", b"signed content")

    url = await storage.get_presigned_url(uri, expires_in_seconds=120)

    async with httpx.AsyncClient() as client:
        response = await client.get(url)
        unsigned = await client.get(url.partition("?")[0])
    assert (response.status_code, response.content) == (200, b"signed content")
    assert unsigned.status_code == 403
    query = parse_qs(urlsplit(url).query)
    assert query["X-Amz-Algorithm"] == ["AWS4-HMAC-SHA256"]
    assert query["X-Amz-Expires"] == ["120"]
    assert f"/{REGION}/s3/" in query["X-Amz-Credential"][0]


async def test_a_presigned_url_is_valid_for_an_hour_by_default(storage: S3Storage) -> None:
    url = await storage.get_presigned_url(await storage.save("a.txt", b"x"))

    assert parse_qs(urlsplit(url).query)["X-Amz-Expires"] == ["3600"]


async def test_objects_stay_reachable_after_another_bucket_is_configured(
    storage: S3Storage, s3_client_provider: Callable[[], Any], s3_admin: Any
) -> None:
    uri = await storage.save("old.txt", b"old")
    reconfigured = S3Storage(OTHER_BUCKET, s3_client_provider)

    assert (await reconfigured.save("new.txt", b"new")).startswith(f"s3://{OTHER_BUCKET}/")
    assert await reconfigured.read(uri) == b"old"
    await reconfigured.delete(uri)
    assert _keys(s3_admin) == []


async def test_a_missing_bucket(
    s3_client_provider: Callable[[], Any],
) -> None:
    """Nothing is stored in it, but saving to it is a configuration error."""
    storage = S3Storage("no-such-bucket", s3_client_provider)

    for operation in (storage.read, storage.delete, storage.get_presigned_url):
        with pytest.raises(StorageObjectNotFoundError):
            await operation("s3://no-such-bucket/key")
    with pytest.raises(ClientError, match="NoSuchBucket"):
        await storage.save("a.txt", b"x")


async def test_the_factory_builds_it_from_the_configuration(
    s3_admin: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From the setting to the bucket, with the credentials of the env layer."""
    settings = Settings(
        _env_file=None, storage_active="s3", aws_s3_bucket=BUCKET, aws_region=REGION
    )
    factory = StorageFactory(ConfigService(None, settings))

    storage = await factory.get_storage_service()
    uri = await storage.save("a.txt", b"configured")

    assert isinstance(storage, S3Storage)
    assert await storage.read(uri) == b"configured"
    assert [f"s3://{BUCKET}/{key}" for key in _keys(s3_admin)] == [uri]


async def test_the_event_loop_keeps_running_during_every_call(
    s3_client_provider: Callable[[], Any],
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
        return s3_client_provider()

    storage = S3Storage(BUCKET, client_after_the_loop_ran)
    uri = await storage.save("a.txt", b"x")
    await storage.read(uri)
    await storage.get_presigned_url(uri)
    await storage.delete(uri)

    assert waits == 4
