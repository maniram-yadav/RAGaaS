"""Unit tests for `S3Storage`: keys, uris, configuration and errors. No network."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
from botocore.exceptions import ClientError

from app.core.config import ConfigService
from app.core.settings import Settings, get_settings
from app.core.storage_factory import StorageFactory
from app.infrastructure.storage import s3
from app.infrastructure.storage.s3 import S3Storage, get_s3_client


@pytest.fixture(autouse=True)
def _aws_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "key")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "secret")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "token")
    for name in ("AWS_S3_BUCKET", "AWS_REGION", "AWS_ENDPOINT_URL", "AWS_ENDPOINT_URL_S3"):
        monkeypatch.delenv(name, raising=False)
    get_settings.cache_clear()
    get_s3_client.cache_clear()
    yield
    get_settings.cache_clear()
    get_s3_client.cache_clear()


def _factory(s3_section: dict[str, Any]) -> StorageFactory:
    config = ConfigService(None, Settings(_env_file=None))
    config._store_cache("storage", {"active": "s3", "s3": s3_section})
    return StorageFactory(config)


async def test_a_long_filename_is_shortened_but_keeps_its_extension() -> None:
    storage = S3Storage("bucket", Mock())

    uri = await storage.save("数" * 508 + ".csv", b"x")

    key = uri.removeprefix("s3://bucket/")
    assert key.endswith("数.csv")
    assert len(key.encode()) <= 1024  # The limit of S3.


@pytest.mark.parametrize("uri", ["s3://", "s3://bucket", "s3://bucket/", "s3:///key", "bucket/key"])
async def test_a_malformed_uri_is_refused(uri: str) -> None:
    with pytest.raises(ValueError, match="s3://bucket/key"):
        await S3Storage("bucket", Mock()).read(uri)


@pytest.mark.parametrize("method", ["read", "delete", "get_presigned_url"])
async def test_denied_access_is_not_reported_as_a_missing_object(method: str) -> None:
    """`delete_document` ignores a missing object, and would lose track of the file."""
    denied = ClientError({"Error": {"Code": "403", "Message": "Forbidden"}}, "HeadObject")
    client = Mock()
    client.get_object.side_effect = client.head_object.side_effect = denied

    with pytest.raises(ClientError, match="Forbidden"):
        await getattr(S3Storage("bucket", lambda: client), method)("s3://bucket/key")
    client.delete_object.assert_not_called()


@pytest.mark.parametrize("bucket", ["bucket", "bucket.with.dots"])
def test_presigned_urls_name_the_regional_endpoint(bucket: str) -> None:
    """The global endpoint answers with a redirect, which breaks the signature."""
    url = get_s3_client("eu-west-1").generate_presigned_url(
        "get_object", Params={"Bucket": bucket, "Key": "key"}
    )

    assert (urlsplit(url).hostname or "").endswith("s3.eu-west-1.amazonaws.com")


def test_the_client_uses_the_configured_credentials() -> None:
    credentials = get_s3_client("eu-west-1")._request_signer._credentials

    assert (credentials.access_key, credentials.secret_key, credentials.token) == (
        "key",
        "secret",
        "token",
    )


def test_without_configured_keys_boto3_looks_for_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = Mock()
    monkeypatch.setattr(s3, "Session", session)
    monkeypatch.setattr(s3, "get_settings", lambda: Settings(_env_file=None, **_NO_KEYS))

    get_s3_client("eu-west-1")

    session.assert_called_once_with(**dict.fromkeys(_NO_KEYS), region_name="eu-west-1")


_NO_KEYS = {"aws_access_key_id": "", "aws_secret_access_key": "", "aws_session_token": ""}


async def test_system_config_takes_precedence_over_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AWS_S3_BUCKET", "env-bucket")
    monkeypatch.setenv("AWS_REGION", "us-east-1")
    regions: list[str] = []
    monkeypatch.setattr(s3, "get_s3_client", lambda region: regions.append(region) or Mock())

    configured = await _factory(
        {"bucket": "bucket", "region": "eu-west-1"}
    ).get_storage_service()
    fallback = await _factory({"bucket": "", "region": ""}).get_storage_service()

    assert (await configured.save("a", b"")).startswith("s3://bucket/")
    assert (await fallback.save("a", b"")).startswith("s3://env-bucket/")
    assert regions == ["eu-west-1", "us-east-1"]


@pytest.mark.parametrize("s3_section", [{}, {"bucket": "bucket"}, {"region": "eu-west-1"}])
async def test_a_missing_bucket_or_region_is_a_clear_error(s3_section: dict[str, str]) -> None:
    with pytest.raises(ValueError, match="storage.s3.bucket and storage.s3.region"):
        await _factory(s3_section).get_storage_service()
