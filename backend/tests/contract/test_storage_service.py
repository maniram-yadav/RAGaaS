"""The contract of `IStorageService`."""

from __future__ import annotations

import asyncio

import pytest

from app.domain.storage.errors import StorageObjectNotFoundError
from app.domain.storage.service import IStorageService
from app.infrastructure.storage.azure import AzureBlobStorage
from app.infrastructure.storage.gcs import GcsStorage
from app.infrastructure.storage.local import LocalFsStorage
from app.infrastructure.storage.s3 import S3Storage
from tests.contract.framework import Contract
from tests.contract.storage_backends import OnAzure, OnGcs, OnLocalFs, OnS3


class StorageServiceContract(Contract):
    interface = IStorageService

    @pytest.fixture
    def subject(self, storage: IStorageService) -> IStorageService:
        return storage

    @pytest.mark.parametrize(
        "content",
        [b"hello", b"", bytes(range(256)), b"line\r\nline\n", b"x" * (9 * 1024 * 1024)],
        ids=["text", "empty", "binary", "line-endings", "9-mib"],
    )
    async def test_reads_back_exactly_what_was_saved(
        self, storage: IStorageService, content: bytes
    ) -> None:
        assert await storage.read(await storage.save("file.bin", content)) == content

    @pytest.mark.parametrize(
        "filename",
        [
            "with space.txt",
            "100% #1 a+b&c=d.txt",
            "%2e%2e%2f.txt",
            "données-数据.csv",
            "line\r\nbreak\x00.txt",
            "trailing.dots..",
            "../../etc/passwd",
            "..\\..\\windows\\system.ini",
            "/absolute/path.txt",
            "..",
            "",
        ],
    )
    async def test_every_filename_works_with_every_method(
        self, storage: IStorageService, filename: str
    ) -> None:
        uri = await storage.save(filename, b"content")

        assert await storage.read(uri) == b"content"
        assert await storage.get_presigned_url(uri)
        await storage.delete(uri)
        with pytest.raises(StorageObjectNotFoundError):
            await storage.read(uri)

    async def test_the_same_filename_never_overwrites(self, storage: IStorageService) -> None:
        uris = await asyncio.gather(*(storage.save("a.txt", b"%d" % n) for n in range(10)))

        assert len(set(uris)) == 10
        assert [await storage.read(uri) for uri in uris] == [b"%d" % n for n in range(10)]

    async def test_delete_removes_only_that_object(self, storage: IStorageService) -> None:
        deleted = await storage.save("a.txt", b"deleted")
        kept = await storage.save("a.txt", b"kept")

        await storage.delete(deleted)

        assert await storage.read(kept) == b"kept"

    @pytest.mark.parametrize("method", ["read", "delete", "get_presigned_url"])
    async def test_an_unknown_uri_is_reported_as_not_found(
        self, storage: IStorageService, method: str
    ) -> None:
        uri = await storage.save("a.txt", b"content")
        await storage.delete(uri)

        with pytest.raises(StorageObjectNotFoundError) as caught:
            await getattr(storage, method)(uri)
        assert caught.value.uri == uri

    @pytest.mark.parametrize("method", ["read", "delete", "get_presigned_url"])
    async def test_a_uri_of_another_backend_is_refused(
        self, storage: IStorageService, method: str
    ) -> None:
        with pytest.raises(ValueError, match="other://"):
            await getattr(storage, method)("other://bucket/key")


class TestLocalFsStorage(OnLocalFs, StorageServiceContract):
    implementation = LocalFsStorage


class TestS3Storage(OnS3, StorageServiceContract):
    implementation = S3Storage


class TestGcsStorage(OnGcs, StorageServiceContract):
    implementation = GcsStorage


class TestAzureBlobStorage(OnAzure, StorageServiceContract):
    implementation = AzureBlobStorage
