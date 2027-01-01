"""The storage backends the `IStorageService` contract runs against.

The same pattern as `backends.py`: a mixin provides the fixture `storage`, so
another backend is one more mixin here and one more subclass of the contract.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from azure.storage.blob import BlobServiceClient
from google.cloud.storage import Client

from app.domain.storage.service import IStorageService
from app.infrastructure.storage.azure import AzureBlobStorage
from app.infrastructure.storage.gcs import GcsStorage
from app.infrastructure.storage.local import LocalFsStorage
from app.infrastructure.storage.s3 import S3Storage
from tests.integration.storage.conftest import BUCKET


class OnLocalFs:
    """Runs the contract against a temporary directory."""

    @pytest.fixture
    def storage(self, tmp_path: Path) -> IStorageService:
        return LocalFsStorage(tmp_path / "storage")


class OnS3:
    """Runs the contract against a local S3 server."""

    @pytest.fixture
    def storage(self, s3_client_provider: Callable[[], Any]) -> IStorageService:
        return S3Storage(BUCKET, s3_client_provider)


class OnGcs:
    """Runs the contract against a local GCS server."""

    @pytest.fixture
    def storage(self, gcs_client: Client) -> IStorageService:
        return GcsStorage(BUCKET, lambda: gcs_client)


class OnAzure:
    """Runs the contract against a local Azure Blob Storage server."""

    @pytest.fixture
    def storage(self, azure_client: BlobServiceClient) -> IStorageService:
        return AzureBlobStorage(BUCKET, lambda: azure_client)
