"""Unit tests for `GcsStorage`: uris, configuration, signing and errors. No network."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock

import pytest
from google.api_core.exceptions import Forbidden
from google.auth import compute_engine
from google.oauth2 import service_account

from app.core.config import ConfigService
from app.core.settings import Settings, get_settings
from app.core.storage_factory import StorageFactory
from app.infrastructure.storage import gcs
from app.infrastructure.storage.gcs import GcsStorage, get_gcs_client

_CLOUD_PLATFORM = "https://www.googleapis.com/auth/cloud-platform"


@pytest.fixture(autouse=True)
def _gcs_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    for name in ("GCS_BUCKET", "STORAGE_EMULATOR_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", "")
    get_settings.cache_clear()
    get_gcs_client.cache_clear()
    yield
    get_settings.cache_clear()
    get_gcs_client.cache_clear()


def _factory(gcs_section: dict[str, Any]) -> StorageFactory:
    config = ConfigService(None, Settings(_env_file=None))
    config._store_cache("storage", {"active": "gcs", "gcs": gcs_section})
    return StorageFactory(config)


def _client(credentials: Any = None) -> tuple[Mock, Mock]:
    """A client and the blob that it returns for every name."""
    client = Mock(_credentials=credentials)
    blob = client.bucket.return_value.blob.return_value
    blob.client = client
    blob.generate_signed_url.return_value = "https://signed"
    return client, blob


@pytest.mark.parametrize("uri", ["gs://", "gs://bucket", "gs://bucket/", "gs:///name", "bucket/x"])
async def test_a_malformed_uri_is_refused(uri: str) -> None:
    with pytest.raises(ValueError, match="gs://bucket/name"):
        await GcsStorage("bucket", Mock()).read(uri)


@pytest.mark.parametrize("method", ["read", "delete", "get_presigned_url"])
async def test_denied_access_is_not_reported_as_a_missing_object(method: str) -> None:
    """`delete_document` ignores a missing object, and would lose track of the file."""
    client, blob = _client()
    denied = Forbidden("denied")
    blob.download_as_bytes.side_effect = blob.delete.side_effect = blob.reload.side_effect = denied

    with pytest.raises(Forbidden):
        await getattr(GcsStorage("bucket", lambda: client), method)("gs://bucket/name")
    blob.generate_signed_url.assert_not_called()


async def test_an_attached_service_account_signs_through_the_iam_api() -> None:
    """Its credentials have no private key, only a token."""
    credentials = compute_engine.Credentials(service_account_email="app@p.iam.gserviceaccount.com")
    client, blob = _client(credentials)
    blob.reload.side_effect = lambda: setattr(credentials, "token", "fresh-token")

    assert await GcsStorage("b", lambda: client).get_presigned_url("gs://b/name") == "https://signed"

    arguments = blob.generate_signed_url.call_args.kwargs
    assert arguments["service_account_email"] == "app@p.iam.gserviceaccount.com"
    assert arguments["access_token"] == "fresh-token"


async def test_credentials_with_a_private_key_sign_locally() -> None:
    credentials = service_account.Credentials(Mock(), "app@p.iam.gserviceaccount.com", "token-uri")
    client, blob = _client(credentials)

    await GcsStorage("b", lambda: client).get_presigned_url("gs://b/name")

    assert "access_token" not in blob.generate_signed_url.call_args.kwargs


def test_without_a_configured_file_google_looks_for_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The scope is the one that signing through the IAM API needs."""
    scopes_seen: list[Any] = []

    def _default(scopes: Any) -> tuple[compute_engine.Credentials, None]:
        scopes_seen.append(list(scopes))
        return compute_engine.Credentials(scopes=scopes, universe_domain="googleapis.com"), None

    monkeypatch.setattr(gcs.google.auth, "default", _default)

    client = get_gcs_client()

    assert scopes_seen == [[_CLOUD_PLATFORM]]
    assert list(client._credentials._scopes) == [_CLOUD_PLATFORM]
    assert get_gcs_client() is client


async def test_system_config_takes_precedence_over_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("GCS_BUCKET", "env-bucket")
    client, _ = _client()
    monkeypatch.setattr(gcs, "get_gcs_client", lambda: client)

    configured = await _factory({"bucket": "bucket"}).get_storage_service()
    fallback = await _factory({"bucket": ""}).get_storage_service()

    assert (await configured.save("a", b"")).startswith("gs://bucket/")
    assert (await fallback.save("a", b"")).startswith("gs://env-bucket/")


async def test_a_missing_bucket_setting_is_a_clear_error() -> None:
    with pytest.raises(ValueError, match="storage.gcs.bucket"):
        await _factory({}).get_storage_service()
