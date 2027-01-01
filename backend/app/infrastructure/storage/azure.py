"""`AzureBlobStorage` — `IStorageService` on Azure Blob Storage.

Self-registers under `"azure"` in `app.core.storage_factory`.

The synchronous client runs in worker threads, like those of the other
backends. The SDK's asynchronous one would need aiohttp and belongs to one event
loop, while each Celery task runs its own.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any, TypeVar

from azure.core.exceptions import ResourceNotFoundError
from azure.storage.blob import BlobSasPermissions, BlobServiceClient, generate_blob_sas

from app.core.settings import get_settings
from app.core.storage_factory import register_storage_service
from app.domain.storage.errors import StorageObjectNotFoundError
from app.domain.storage.service import IStorageService
from app.infrastructure.storage.filenames import new_object_name

_SCHEME = "azure://"

_T = TypeVar("_T")


def _parse_uri(uri: str) -> tuple[str, str, str]:
    """Split a uri into account, container and blob name, which is not percent-encoded."""
    account, _, path = uri.removeprefix(_SCHEME).partition("/")
    container, _, name = path.partition("/")
    if not uri.startswith(_SCHEME) or not account or not container or not name:
        raise ValueError(
            "AzureBlobStorage cannot resolve a uri that isn't "
            f"azure://account/container/name: {uri!r}"
        )
    return account, container, name


class AzureBlobStorage(IStorageService):
    """Stores each file as one block blob named `<uuid4hex>_<filename>`.

    New blobs go to `container`. Existing ones are looked up in the container
    named by their uri, so they stay reachable after another one is configured.

    The uri also names the storage account, because container names are only
    unique within one. Otherwise, after a change of account, existing files would
    look deleted instead of being refused.
    """

    def __init__(self, container: str, get_client: Callable[[], BlobServiceClient]) -> None:
        """Create the storage.

        Args:
            container: Where new blobs are stored. It must already exist.
            get_client: Returns the client, which must have an account key. Called
                in a worker thread for every operation, so it should return a
                cached one.
        """
        self._container = container
        self._get_client = get_client

    async def save(self, filename: str, content: bytes) -> str:
        # Azure advises against names that end with a dot.
        name = new_object_name(filename).rstrip(".")

        def _upload() -> str:
            client = self._get_client()
            # The name is unique, so nothing is overwritten. Forbidding it would
            # make a retry fail if only the reply to the first attempt was lost.
            client.get_blob_client(self._container, name).upload_blob(content, overwrite=True)
            return f"{_SCHEME}{client.account_name}/{self._container}/{name}"

        return await asyncio.to_thread(_upload)

    async def read(self, uri: str) -> bytes:
        return await self._with_blob(uri, lambda blob: blob.download_blob().readall())

    async def delete(self, uri: str) -> None:
        # Azure refuses to delete a blob that has snapshots without them.
        await self._with_blob(uri, lambda blob: blob.delete_blob(delete_snapshots="include"))

    async def get_presigned_url(self, uri: str, expires_in_seconds: int = 3600) -> str:
        def _presign(blob: Any) -> str:
            # Signing happens locally and would succeed for a missing blob.
            blob.get_blob_properties()
            signature = generate_blob_sas(
                account_name=blob.account_name,
                container_name=blob.container_name,
                blob_name=blob.blob_name,
                account_key=blob.credential.account_key,
                permission=BlobSasPermissions(read=True),
                expiry=datetime.now(UTC) + timedelta(seconds=expires_in_seconds),
            )
            return f"{blob.url}?{signature}"

        return await self._with_blob(uri, _presign)

    async def _with_blob(self, uri: str, operation: Callable[[Any], _T]) -> _T:
        """Run `operation` in a worker thread; errors such as denied access pass through."""
        account, container, name = _parse_uri(uri)

        def _run() -> _T:
            client = self._get_client()
            if account != client.account_name:
                raise ValueError(
                    f"{uri!r} is in another storage account than the configured "
                    f"{client.account_name!r}"
                )
            return operation(client.get_blob_client(container, name))

        try:
            return await asyncio.to_thread(_run)
        except ResourceNotFoundError as exc:
            raise StorageObjectNotFoundError(uri) from exc


@lru_cache
def get_blob_service_client() -> BlobServiceClient:
    """Return the process-wide client, so its connections are pooled.

    Raises:
        ValueError: if the connection string is missing, malformed or has no
            account key, without which presigned URLs can't be signed.
    """
    connection_string = get_settings().azure_storage_connection_string.get_secret_value()
    if not connection_string:
        raise ValueError("The azure storage backend needs AZURE_STORAGE_CONNECTION_STRING")
    client = BlobServiceClient.from_connection_string(connection_string)
    if not hasattr(client.credential, "account_key"):
        raise ValueError("AZURE_STORAGE_CONNECTION_STRING must contain an AccountKey")
    return client


@register_storage_service("azure")
def _build_azure_storage(storage_section: dict[str, Any]) -> IStorageService:
    """Registry builder: the container from `storage.azure`, falling back to the env layer.

    Raises:
        ValueError: if it is configured nowhere, or the connection string is unusable.
    """
    azure_section = storage_section.get("azure") or {}
    container = azure_section.get("container") or get_settings().azure_storage_container
    if not container:
        raise ValueError(
            "The azure storage backend needs storage.azure.container (or AZURE_STORAGE_CONTAINER)"
        )
    get_blob_service_client()  # Uses no network; reports a configuration error early.
    return AzureBlobStorage(container, get_blob_service_client)
