"""A local S3 server (moto), reached over HTTP like the real one."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from typing import Any

import boto3
import pytest
from moto.server import ThreadedMotoServer

from app.core.settings import get_settings
from app.infrastructure.storage.s3 import get_s3_client

REGION = "eu-west-1"
BUCKET = "test-bucket"
OTHER_BUCKET = "other-bucket"


@pytest.fixture(scope="session")
def s3_endpoint() -> Iterator[str]:
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.stop()


@pytest.fixture
def s3_env(s3_endpoint: str, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """Sends the application's own S3 client to the local server.

    The credentials are fake and the developer's AWS profile is ignored, so
    nothing here could be accepted by the real AWS.
    """
    for name in [name for name in os.environ if name.startswith("AWS_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("AWS_CONFIG_FILE", os.devnull)
    monkeypatch.setenv("AWS_SHARED_CREDENTIALS_FILE", os.devnull)
    monkeypatch.setenv("AWS_EC2_METADATA_DISABLED", "true")
    monkeypatch.setenv("AWS_ENDPOINT_URL_S3", s3_endpoint)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-key")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret")
    get_settings.cache_clear()
    get_s3_client.cache_clear()
    try:
        yield
    finally:
        get_settings.cache_clear()
        get_s3_client.cache_clear()


@pytest.fixture
def s3_admin(s3_env: None, s3_endpoint: str) -> Iterator[Any]:
    """A separate client to look behind the storage, with two empty buckets."""
    client = boto3.client(
        "s3",
        endpoint_url=s3_endpoint,
        region_name=REGION,
        aws_access_key_id="test-key",
        aws_secret_access_key="test-secret",
    )
    for bucket in (BUCKET, OTHER_BUCKET):
        client.create_bucket(
            Bucket=bucket, CreateBucketConfiguration={"LocationConstraint": REGION}
        )
    try:
        yield client
    finally:
        for bucket in (BUCKET, OTHER_BUCKET):
            for item in client.list_objects_v2(Bucket=bucket).get("Contents", []):
                client.delete_object(Bucket=bucket, Key=item["Key"])
            client.delete_bucket(Bucket=bucket)


@pytest.fixture
def s3_client_provider(s3_admin: Any) -> Callable[[], Any]:
    """What `S3Storage` takes: the application's client, with its real settings."""
    return lambda: get_s3_client(REGION)
