"""`GcsStorage` — `IStorageService` on Google Cloud Storage.

Self-registers under `"gcs"` in `app.core.storage_factory`.

The client library is synchronous, so everything that may use the network runs
in a worker thread. That includes creating the client, which can ask the
metadata server for credentials.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import timedelta
from functools import lru_cache
from typing import Any, TypeVar

import google.auth
from google.api_core.exceptions import NotFound
from google.auth.credentials import Signing
from google.cloud.storage import Client

from app.core.settings import get_settings
from app.core.storage_factory import register_storage_service
from app.domain.storage.errors import StorageObjectNotFoundError
from app.domain.storage.service import IStorageService
from app.infrastructure.storage.filenames import new_object_name

_SCHEME = "gs://"

#: Signing through the IAM API needs more than the client's own storage scopes.
#: What the service account may do is still decided by its roles.
_SCOPES = ("https://www.googleapis.com/auth/cloud-platform",)

_T = TypeVar("_T")


def _parse_uri(uri: str) -> tuple[str, str]:
    """Split a uri into bucket and object name, which is not percent-encoded."""
    bucket, _, name = uri.removeprefix(_SCHEME).partition("/")
    if not uri.startswith(_SCHEME) or not bucket or not name:
        raise ValueError(f"GcsStorage cannot resolve a uri that isn't gs://bucket/name: {uri!r}")
    return bucket, name


class GcsStorage(IStorageService):
    """Stores each file as one object named `<uuid4hex>_<filename>`.

    New objects go to `bucket`. Existing ones are looked up in the bucket named
    by their uri, so they stay reachable after another bucket is configured.
    """

    def __init__(self, bucket: str, get_client: Callable[[], Any]) -> None:
        """Create the storage.

        Args:
            bucket: Where new objects are stored. It must already exist.
            get_client: Returns the `google.cloud.storage.Client`. Called in a
                worker thread for every operation, so it should return a cached one.
        """
        self._bucket = bucket
        self._get_client = get_client

    async def save(self, filename: str, content: bytes) -> str:
        name = new_object_name(filename)

        def _upload() -> None:
            blob = self._get_client().bucket(self._bucket).blob(name)
            blob.upload_from_string(content, content_type="application/octet-stream")

        await asyncio.to_thread(_upload)
        return f"{_SCHEME}{self._bucket}/{name}"

    async def read(self, uri: str) -> bytes:
        return await self._with_blob(uri, lambda blob: blob.download_as_bytes())

    async def delete(self, uri: str) -> None:
        await self._with_blob(uri, lambda blob: blob.delete())

    async def get_presigned_url(self, uri: str, expires_in_seconds: int = 3600) -> str:
        def _presign(blob: Any) -> str:
            # Signing would succeed for a missing object. This request also
            # refreshes the access token that `_signing_arguments` may need.
            blob.reload()
            return blob.generate_signed_url(
                version="v4",
                method="GET",
                expiration=timedelta(seconds=expires_in_seconds),
                **_signing_arguments(blob.client),
            )

        return await self._with_blob(uri, _presign)

    async def _with_blob(self, uri: str, operation: Callable[[Any], _T]) -> _T:
        """Run `operation` in a worker thread; errors such as denied access pass through."""
        bucket, name = _parse_uri(uri)
        try:
            return await asyncio.to_thread(
                lambda: operation(self._get_client().bucket(bucket).blob(name))
            )
        except NotFound as exc:
            raise StorageObjectNotFoundError(uri) from exc


def _signing_arguments(client: Any) -> dict[str, str]:
    """What `generate_signed_url` needs if the credentials have no private key.

    An attached service account (Cloud Run, GKE, a VM) is such a case: Google's
    IAM API then signs for it. Other credentials without a key, such as a
    developer's own login, can't sign, and the library says so.
    """
    credentials = client._credentials  # There is no public accessor.
    email = getattr(credentials, "service_account_email", None)
    if isinstance(credentials, Signing) or not email:
        return {}
    return {"service_account_email": email, "access_token": credentials.token}


@lru_cache
def get_gcs_client() -> Client:
    """Return the process-wide client, so its connections are pooled.

    Without a configured credentials file, Google's library looks for
    credentials itself (an attached service account, for example).
    """
    path = get_settings().google_application_credentials
    if path:
        # Deprecated only for files from untrusted sources; this one is the
        # operator's. Unlike its replacements, it accepts every type of file.
        credentials, _ = google.auth.load_credentials_from_file(path, scopes=_SCOPES)
    else:
        credentials, _ = google.auth.default(scopes=_SCOPES)
    # Only creating or listing buckets needs a project.
    return Client(project=None, credentials=credentials)


@register_storage_service("gcs")
def _build_gcs_storage(storage_section: dict[str, Any]) -> IStorageService:
    """Registry builder: the bucket from `storage.gcs`, falling back to the env layer.

    Raises:
        ValueError: if it is configured nowhere.
    """
    gcs_section = storage_section.get("gcs") or {}
    bucket = gcs_section.get("bucket") or get_settings().gcs_bucket
    if not bucket:
        raise ValueError("The gcs storage backend needs storage.gcs.bucket (or GCS_BUCKET)")
    return GcsStorage(bucket, get_gcs_client)
