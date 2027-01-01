"""Local servers for the cloud storage backends, reached over HTTP like the real ones.

S3 is moto, in this process. GCS (fake-gcs-server) and Azure (Azurite, Microsoft's
own emulator) run in containers. The application's own clients are used, with
fake credentials that no real cloud would accept.
"""

from __future__ import annotations

import base64
import json
import os
import threading
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import boto3
import httpx
import pytest
from azure.storage.blob import BlobServiceClient
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from google.cloud.storage import Client
from moto.server import ThreadedMotoServer
from testcontainers.core.container import DockerContainer
from testcontainers.core.waiting_utils import wait_for_logs

from app.core.settings import get_settings
from app.infrastructure.storage.azure import get_blob_service_client
from app.infrastructure.storage.gcs import get_gcs_client
from app.infrastructure.storage.s3 import get_s3_client

REGION = "eu-west-1"
BUCKET = "test-bucket"
OTHER_BUCKET = "other-bucket"

GCS_ACCOUNT = "signer@test-project.iam.gserviceaccount.com"

AZURE_ACCOUNT = "testaccount"
AZURE_KEY = base64.b64encode(b"test-account-key").decode()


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


@pytest.fixture(scope="session")
def gcs_endpoint() -> Iterator[str]:
    container = (
        DockerContainer("fsouza/fake-gcs-server:1.52.2")
        .with_command("-scheme http -backend memory")
        .with_exposed_ports(4443)
    )
    with container:
        wait_for_logs(container, "server started", timeout=60)
        address = f"{container.get_container_host_ip()}:{container.get_exposed_port(4443)}"
        # It must know its address for large uploads and for the signed URLs.
        httpx.put(
            f"http://{address}/_internal/config",
            json={"externalUrl": f"http://{address}", "publicHost": address},
        ).raise_for_status()
        yield f"http://{address}"


class _TokenHandler(BaseHTTPRequestHandler):
    """Stands in for Google's OAuth server: every request gets a token."""

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        body = json.dumps({"access_token": "test-token", "expires_in": 3600}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:
        pass


@pytest.fixture(scope="session")
def gcs_credentials_file(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Path]:
    """A service account key file with a new key and a local OAuth server."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    server = ThreadingHTTPServer(("127.0.0.1", 0), _TokenHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    path = tmp_path_factory.mktemp("gcs") / "credentials.json"
    path.write_text(
        json.dumps(
            {
                "type": "service_account",
                "project_id": "test-project",
                "private_key_id": "test",
                "private_key": key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                ).decode(),
                "client_email": GCS_ACCOUNT,
                "token_uri": f"http://127.0.0.1:{server.server_port}/token",
            }
        )
    )
    try:
        yield path
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def gcs_client(
    gcs_endpoint: str, gcs_credentials_file: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Client]:
    """The application's own client, sent to the local server, with two empty buckets."""
    monkeypatch.setenv("STORAGE_EMULATOR_HOST", gcs_endpoint)
    monkeypatch.setenv("GOOGLE_APPLICATION_CREDENTIALS", str(gcs_credentials_file))
    get_settings.cache_clear()
    get_gcs_client.cache_clear()
    client = get_gcs_client()
    buckets = [client.create_bucket(name, project="p") for name in (BUCKET, OTHER_BUCKET)]
    try:
        yield client
    finally:
        for bucket in buckets:
            bucket.delete(force=True)
        get_settings.cache_clear()
        get_gcs_client.cache_clear()


@pytest.fixture(scope="session")
def azure_endpoint() -> Iterator[str]:
    container = (
        DockerContainer("mcr.microsoft.com/azure-storage/azurite:3.35.0")
        # The SDK is newer than the API versions that this release knows.
        .with_command("azurite-blob --blobHost 0.0.0.0 --inMemoryPersistence --skipApiVersionCheck")
        .with_env("AZURITE_ACCOUNTS", f"{AZURE_ACCOUNT}:{AZURE_KEY}")
        .with_exposed_ports(10000)
    )
    with container:
        wait_for_logs(container, "successfully listens", timeout=60)
        address = f"{container.get_container_host_ip()}:{container.get_exposed_port(10000)}"
        yield f"http://{address}/{AZURE_ACCOUNT}"


@pytest.fixture
def azure_client(
    azure_endpoint: str, monkeypatch: pytest.MonkeyPatch
) -> Iterator[BlobServiceClient]:
    """The application's own client, sent to the local server, with two empty containers."""
    monkeypatch.setenv(
        "AZURE_STORAGE_CONNECTION_STRING",
        f"AccountName={AZURE_ACCOUNT};AccountKey={AZURE_KEY};BlobEndpoint={azure_endpoint}",
    )
    get_settings.cache_clear()
    get_blob_service_client.cache_clear()
    client = get_blob_service_client()
    containers = [client.create_container(name) for name in (BUCKET, OTHER_BUCKET)]
    try:
        yield client
    finally:
        for container in containers:
            container.delete_container()
        get_settings.cache_clear()
        get_blob_service_client.cache_clear()
