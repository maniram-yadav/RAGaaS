"""Unit tests for `AzureBlobStorage`: uris, configuration and errors. No network."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any
from unittest.mock import Mock

import pytest
from azure.core.exceptions import ClientAuthenticationError

from app.core.config import ConfigService
from app.core.settings import Settings, get_settings
from app.core.storage_factory import StorageFactory
from app.infrastructure.storage import azure
from app.infrastructure.storage.azure import AzureBlobStorage, get_blob_service_client

_CONNECTION_STRING = (
    "DefaultEndpointsProtocol=https;AccountName=account;AccountKey=a2V5;"
    "EndpointSuffix=core.windows.net"
)


@pytest.fixture(autouse=True)
def _azure_env(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("AZURE_STORAGE_CONTAINER", raising=False)
    monkeypatch.setenv("AZURE_STORAGE_CONNECTION_STRING", _CONNECTION_STRING)
    get_settings.cache_clear()
    get_blob_service_client.cache_clear()
    yield
    get_settings.cache_clear()
    get_blob_service_client.cache_clear()


def _factory(azure_section: dict[str, Any]) -> StorageFactory:
    config = ConfigService(None, Settings(_env_file=None))
    config._store_cache("storage", {"active": "azure", "azure": azure_section})
    return StorageFactory(config)


@pytest.mark.parametrize(
    "uri",
    [
        "azure://",
        "azure://account",
        "azure://account/container",
        "azure://account/container/",
        "azure:///container/name",
        "azure://account//name",
        "account/container/name",
    ],
)
async def test_a_malformed_uri_is_refused(uri: str) -> None:
    with pytest.raises(ValueError, match="azure://account/container/name"):
        await AzureBlobStorage("container", Mock()).read(uri)


@pytest.mark.parametrize("method", ["read", "delete", "get_presigned_url"])
async def test_a_blob_of_another_account_is_refused(method: str) -> None:
    """Reported as missing, `delete_document` would lose track of the file."""
    client = Mock(account_name="account")

    with pytest.raises(ValueError, match="another storage account"):
        await getattr(AzureBlobStorage("container", lambda: client), method)(
            "azure://old-account/container/name"
        )
    client.get_blob_client.assert_not_called()


@pytest.mark.parametrize("method", ["read", "delete", "get_presigned_url"])
async def test_denied_access_is_not_reported_as_a_missing_blob(method: str) -> None:
    client = Mock(account_name="account")
    blob = client.get_blob_client.return_value
    denied = ClientAuthenticationError("denied")
    blob.download_blob.side_effect = blob.delete_blob.side_effect = denied
    blob.get_blob_properties.side_effect = denied

    with pytest.raises(ClientAuthenticationError):
        await getattr(AzureBlobStorage("container", lambda: client), method)(
            "azure://account/container/name"
        )


async def test_a_name_never_ends_with_a_dot() -> None:
    """Azure advises against such names."""
    client = Mock(account_name="account")

    uri = await AzureBlobStorage("container", lambda: client).save("name..", b"")

    assert uri.endswith("_name")


async def test_system_config_takes_precedence_over_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("AZURE_STORAGE_CONTAINER", "env-container")
    client = Mock(account_name="account")
    monkeypatch.setattr(azure, "get_blob_service_client", lambda: client)

    configured = await _factory({"container": "container"}).get_storage_service()
    fallback = await _factory({"container": ""}).get_storage_service()

    assert (await configured.save("a", b"")).startswith("azure://account/container/")
    assert (await fallback.save("a", b"")).startswith("azure://account/env-container/")


async def test_a_missing_container_setting_is_a_clear_error() -> None:
    with pytest.raises(ValueError, match="storage.azure.container"):
        await _factory({}).get_storage_service()


@pytest.mark.parametrize(
    ("connection_string", "message"),
    [
        ("", "needs AZURE_STORAGE_CONNECTION_STRING"),
        ("nonsense", "malformed"),
        (
            "BlobEndpoint=https://account.blob.core.windows.net;SharedAccessSignature=sv=1&sig=x",
            "AccountKey",
        ),
    ],
)
async def test_an_unusable_connection_string_is_a_clear_error(
    monkeypatch: pytest.MonkeyPatch, connection_string: str, message: str
) -> None:
    monkeypatch.setenv("AZURE_STORAGE_CONNECTION_STRING", connection_string)

    with pytest.raises(ValueError, match=message):
        await _factory({"container": "container"}).get_storage_service()


def test_the_client_is_cached_and_uses_the_configured_account() -> None:
    client = get_blob_service_client()

    assert client.account_name == "account"
    assert client.url == "https://account.blob.core.windows.net/"
    assert get_blob_service_client() is client
