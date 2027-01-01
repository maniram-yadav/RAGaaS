"""`S3Storage` — `IStorageService` on Amazon S3, through boto3.

Self-registers under `"s3"` in `app.core.storage_factory`.

boto3 is synchronous, so everything that may use the network runs in a worker
thread. That includes creating the client, which can ask the instance metadata
service for credentials.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import lru_cache, partial
from typing import Any, TypeVar
from uuid import uuid4

from boto3.session import Session
from botocore.config import Config
from botocore.exceptions import ClientError

from app.core.settings import get_settings
from app.core.storage_factory import register_storage_service
from app.domain.storage.errors import StorageObjectNotFoundError
from app.domain.storage.service import IStorageService
from app.infrastructure.storage.filenames import sanitize_filename

_SCHEME = "s3://"

#: S3 limits a key to 1024 bytes, and `documents.storage_uri` holds 1024 characters.
_MAX_NAME_BYTES = 200

#: The reply to a HEAD request has no body, so its code is only the HTTP status.
_NOT_FOUND_CODES = frozenset({"NoSuchKey", "NoSuchBucket", "404"})

_T = TypeVar("_T")


def _new_key(filename: str) -> str:
    """A unique key ending in the (possibly shortened) name, so the extension is kept."""
    name = sanitize_filename(filename).encode("utf-8", "replace")[-_MAX_NAME_BYTES:]
    return f"{uuid4().hex}_{name.decode('utf-8', 'ignore')}"


def _parse_uri(uri: str) -> tuple[str, str]:
    """Split a uri into bucket and key. The key is stored as it is, not percent-encoded."""
    bucket, _, key = uri.removeprefix(_SCHEME).partition("/")
    if not uri.startswith(_SCHEME) or not bucket or not key:
        raise ValueError(f"S3Storage cannot resolve a uri that isn't s3://bucket/key: {uri!r}")
    return bucket, key


class S3Storage(IStorageService):
    """Stores each file as one object named `<uuid4hex>_<filename>`.

    New objects go to `bucket`. Existing ones are looked up in the bucket named
    by their uri, so they stay reachable after another bucket is configured.
    """

    def __init__(self, bucket: str, get_client: Callable[[], Any]) -> None:
        """Create the storage.

        Args:
            bucket: Where new objects are stored. It must already exist.
            get_client: Returns the boto3 S3 client. Called in a worker thread
                for every operation, so it should return a cached one.
        """
        self._bucket = bucket
        self._get_client = get_client

    async def save(self, filename: str, content: bytes) -> str:
        key = _new_key(filename)

        def _put() -> None:
            self._get_client().put_object(Bucket=self._bucket, Key=key, Body=content)

        await asyncio.to_thread(_put)
        return f"{_SCHEME}{self._bucket}/{key}"

    async def read(self, uri: str) -> bytes:
        bucket, key = _parse_uri(uri)

        def _get() -> bytes:
            return self._get_client().get_object(Bucket=bucket, Key=key)["Body"].read()

        return await _translate_not_found(uri, _get)

    async def delete(self, uri: str) -> None:
        bucket, key = _parse_uri(uri)

        def _delete() -> None:
            client = self._get_client()
            # S3 reports success for deleting a missing object, so check first.
            client.head_object(Bucket=bucket, Key=key)
            client.delete_object(Bucket=bucket, Key=key)

        await _translate_not_found(uri, _delete)

    async def get_presigned_url(self, uri: str, expires_in_seconds: int = 3600) -> str:
        bucket, key = _parse_uri(uri)

        def _presign() -> str:
            client = self._get_client()
            # Signing happens locally and would succeed for a missing object.
            client.head_object(Bucket=bucket, Key=key)
            return client.generate_presigned_url(
                "get_object",
                Params={"Bucket": bucket, "Key": key},
                ExpiresIn=expires_in_seconds,
            )

        return await _translate_not_found(uri, _presign)


async def _translate_not_found(uri: str, operation: Callable[[], _T]) -> _T:
    """Run `operation` in a worker thread; other errors, such as denied access, pass through."""
    try:
        return await asyncio.to_thread(operation)
    except ClientError as exc:
        if exc.response["Error"]["Code"] in _NOT_FOUND_CODES:
            raise StorageObjectNotFoundError(uri) from exc
        raise


@lru_cache
def get_s3_client(region: str) -> Any:
    """Return the process-wide client for `region`, so its connections are pooled.

    Without configured keys, boto3 looks for credentials itself (an IAM role,
    for example).
    """
    settings = get_settings()
    # Not `boto3.client()`: its shared default session isn't thread-safe.
    session = Session(
        aws_access_key_id=settings.aws_access_key_id.get_secret_value() or None,
        aws_secret_access_key=settings.aws_secret_access_key.get_secret_value() or None,
        aws_session_token=settings.aws_session_token.get_secret_value() or None,
        region_name=region,
    )
    # "virtual" makes presigned URLs name the region's own endpoint. The global
    # one, boto3's default for them, redirects, and the signature then fails.
    config = Config(signature_version="s3v4", s3={"addressing_style": "virtual"})
    return session.client("s3", config=config)


@register_storage_service("s3")
def _build_s3_storage(storage_section: dict[str, Any]) -> IStorageService:
    """Registry builder: bucket and region from `storage.s3`, falling back to the env layer.

    Raises:
        ValueError: if either is configured nowhere.
    """
    settings = get_settings()
    s3_section = storage_section.get("s3") or {}
    bucket = s3_section.get("bucket") or settings.aws_s3_bucket
    region = s3_section.get("region") or settings.aws_region
    if not bucket or not region:
        raise ValueError(
            "The s3 storage backend needs storage.s3.bucket and storage.s3.region "
            "(or AWS_S3_BUCKET and AWS_REGION)"
        )
    return S3Storage(bucket, partial(get_s3_client, region))
