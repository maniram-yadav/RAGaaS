# File storage

## Overview

Establishes the file-storage abstraction used by every feature that persists raw file bytes (document
uploads first, STORY-010), with four backends: the local disk, Amazon S3,
Google Cloud Storage and Azure Blob Storage. Implements plan
§4.9/§4.10/§5's Dependency Inversion/Open-Closed decisions for storage exactly as
`RepositoryFactory` (STORY-004) did for the DB layer: business logic and API routers depend only on
`app.domain.storage.service.IStorageService`, never on a concrete `LocalFsStorage`/`S3Storage`/...
class, and the active backend is resolved at runtime through a registry-based `StorageFactory` reading
`system_config.storage.active` via `ConfigService` (STORY-003). STORY-046 added
`S3Storage` this way, and STORY-047 `GcsStorage` and `AzureBlobStorage`.

## Interfaces / contracts

- `app.domain.storage.service.IStorageService` — ABC with `save(filename, content) -> uri`,
  `read(uri) -> bytes`, `delete(uri) -> None`, `get_presigned_url(uri, expires_in_seconds=3600) -> str`,
  all `async`. `uri` is an opaque, backend-scoped token — callers must never parse or construct one
  themselves, only pass back whatever `save()` returned.
- `app.domain.storage.errors.StorageObjectNotFoundError` — stable domain-level exception every
  `IStorageService` implementation must raise for an unknown `uri` (not a driver-specific exception like
  `FileNotFoundError`/`botocore.exceptions.ClientError`), so callers can catch one exception type
  regardless of active backend.
- `app.infrastructure.storage.local.LocalFsStorage` — the concrete local-disk `IStorageService`.
  `save()` writes a new file named `<uuid4hex>_<sanitized-filename>` under a configurable `base_path`
  (created lazily if missing) and returns its absolute path as a `file://` URI
  (`pathlib.Path.as_uri()`, RFC 8089 — portable across Windows and POSIX; round-tripped back to a `Path`
  via `urllib.request.url2pathname`). The incoming `filename` is sanitized (directory components
  stripped and control characters replaced, by `sanitize_filename` in `filenames.py`, which all backends share) so a crafted value
  like `"../../etc/passwd"` can't escape `base_path`. File I/O runs off the
  event loop via `asyncio.to_thread`. Self-registers as the `"local"` backend builder on import.
  - **Documented `get_presigned_url()` behavior**: local storage has no HTTP layer in front of it, so
    there is no real time-limited "presigned URL" concept. After confirming the object exists, this
    implementation returns the same `file://` URI unchanged (a served-path stub) — callers running
    against local storage should not expect a browser-fetchable HTTP(S) URL from this method. The cloud
    backends return real expiring ones.
- `app.infrastructure.storage.s3.S3Storage` — files as objects in an S3 bucket; see below.
- `app.infrastructure.storage.gcs.GcsStorage` — files as objects in a GCS bucket; see below.
- `app.infrastructure.storage.azure.AzureBlobStorage` — files as blobs in an Azure container; see below.
- `app.core.storage_factory.StorageFactory` — resolves `system_config.storage.active` via
  `ConfigService` and dispatches to the registered builder for that backend name, passing it the whole
  resolved `storage` section (unlike `RepositoryFactory`'s zero-arg builders: a storage backend's target
  — local base path, S3 bucket/region, ... — is itself a `system_config` tunable, not bootstrap-only
  connection info, so each builder picks its own sub-section out of what it's given).
  `get_storage_factory()` is the cached process-wide singleton accessor.
- `app.core.storage_factory.register_storage_service(backend: str)` / `STORAGE_SERVICE_REGISTRY` — the
  registry decorator + dict. Adding a new storage backend is exactly: (1) a new module
  that implements `IStorageService` and calls `register_storage_service("<name>")` on itself, and
  (2) one new string in `StorageFactory`'s `_STORAGE_SERVICE_MODULES` tuple.
  `StorageFactory.get_storage_service()`'s resolution logic itself never changes (Open/Closed).

### `S3Storage`

- `save()` stores one object named `<uuid4hex>_<filename>` and returns `s3://<bucket>/<key>`. The key is not
  percent-encoded. Only the last 200 bytes of a longer filename are kept, including the extension.
- The other methods use the bucket named by the uri, so files stay reachable after `storage.s3.bucket` changes, as long
  as the new region and credentials also work for the old bucket.
- A missing object or bucket raises `StorageObjectNotFoundError`. Other errors, such as denied access, stay botocore
  errors, so that deleting a document can't lose track of a file that still exists. S3 reports a missing object
  as denied access to credentials without `s3:ListBucket`.
- `get_presigned_url()` checks that the object exists, then signs a URL for the region's own endpoint. S3 accepts at most
  7 days (604800 seconds), and a URL signed with temporary credentials stops working when they expire.
- boto3 is synchronous, so every call runs in a worker thread, including creating the client. `get_s3_client(region)`
  caches one client per region for the process.

Before setting `storage.active` to `s3`, create the bucket (the app doesn't) and allow `s3:PutObject`, `s3:GetObject`,
`s3:DeleteObject` and `s3:ListBucket`. Limits:

- Switching doesn't move files. A document stored by the other backend can't be read or deleted while `s3` is active.
- If the bucket has versioning, deleting a document leaves the old version of its file there. Use a lifecycle rule to
  remove those.
- S3-compatible servers are not a supported setting. The tests reach theirs through boto3's own
  `AWS_ENDPOINT_URL_S3`, which works here only with an IP address, because bucket names otherwise become part of the host.

### `GcsStorage`

Works like `S3Storage` (unique names, old buckets, missing objects, worker threads), with these differences:

- Uris are `gs://<bucket>/<name>`. `get_gcs_client()` caches one client for the process.
- `get_presigned_url()` signs with the private key of the credentials file. Without one, an attached service account (Cloud
  Run, GKE, a VM) has Google's IAM API sign, which needs `roles/iam.serviceAccountTokenCreator` on itself. A developer's own
  `gcloud` login can't sign. URLs are valid for at most 7 days; those signed by Google's IAM API can stop working earlier.

Before setting `storage.active` to `gcs`, create the bucket and allow `storage.objects.create`, `storage.objects.get`,
`storage.objects.delete` and `storage.objects.list`. Without the last one, GCS reports a missing object as denied access.

### `AzureBlobStorage`

Works like `S3Storage` too, with these differences:

- Uris are `azure://<account>/<container>/<name>`. Container names are only unique within a storage account, so a uri of
  another account than the configured one is refused with a `ValueError`. Otherwise its file would look deleted.
- `AZURE_STORAGE_CONNECTION_STRING` must contain an `AccountKey`, which signs the presigned URLs. A connection string with a
  shared access signature, and managed identities, are not supported.
- Changing the account key makes all presigned URLs invalid. `get_blob_service_client()` caches one client for the
  process, so a changed connection string needs a restart.
- Deleting a file also deletes its snapshots.

Before setting `storage.active` to `azure`, create the container.

For both: switching doesn't move files, and soft delete or versioning keeps deleted files for a while. New GCS buckets have
soft delete (7 days) switched on by default.

## Config knobs

- `system_config.storage.active` (default `"local"` via `STORAGE_ACTIVE` in `.env.example`) — resolved
  through `ConfigService.get("storage")` and read by `StorageFactory.get_storage_service()` to pick the
  registered backend.
- `system_config.storage.local.base_path` (default `./var/storage` via `LOCAL_STORAGE_BASE_PATH` in
  `.env.example`) — read by the `"local"` registry builder to construct `LocalFsStorage`.
- `system_config.storage.s3.bucket`, `system_config.storage.s3.region` (fallbacks `AWS_S3_BUCKET`, `AWS_REGION`) — both
  are required when `s3` is active.
- `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, and `AWS_SESSION_TOKEN` for temporary credentials — env only. Leave them
  empty to let boto3 find credentials itself, such as an IAM role.
- `system_config.storage.gcs.bucket` (fallback `GCS_BUCKET`) — required when `gcs` is active.
- `GOOGLE_APPLICATION_CREDENTIALS` — env only: the path of a credentials file. Leave it empty to let Google's library find
  credentials itself, such as an attached service account.
- `system_config.storage.azure.container` (fallback `AZURE_STORAGE_CONTAINER`) — required when `azure` is active.
- `AZURE_STORAGE_CONNECTION_STRING` — env only, required when `azure` is active.

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

- `backend/tests/unit/domain/storage/test_service.py` — `IStorageService`'s abstractness and exact
  method set. No filesystem access.
- `backend/tests/unit/infrastructure/storage/test_local.py` — round-trip save→read→delete against a
  `tmp_path`, lazy `base_path` directory creation, unique `uri` per `save()` call even for the same
  filename, path-traversal sanitization, `StorageObjectNotFoundError` for read/delete/`get_presigned_url`
  of an unknown `uri`, and the documented `get_presigned_url` stub behavior (returns the same `file://`
  URI). No real project directory is touched.
- `backend/tests/unit/core/test_storage_factory.py` — registry-based dispatch: `"local"` is registered
  by default, registering a new backend is purely additive (existing entries untouched), dispatch by
  `system_config.storage.active` (including the `"local"` default when `active` is unset), a real
  `LocalFsStorage` resolved with the configured `base_path`, and a clean `ValueError` for an
  unregistered backend. Uses a fake `IStorageService`/`ConfigService`, no real filesystem/DB dependency
  beyond `tmp_path`.
- `backend/tests/contract/test_storage_service.py` — the contract of `IStorageService`, run against all four
  backends. To add a backend, add a mixin to `storage_backends.py` and a subclass of the contract.
- `backend/tests/integration/storage/test_s3.py` — what is specific to S3: downloading through a presigned URL, changing
  the bucket, resolution through `StorageFactory`, and not blocking the event loop.
- `backend/tests/unit/infrastructure/storage/test_s3.py` — keys, uris, configuration, credentials and denied access.
- `backend/tests/integration/storage/test_gcs.py`, `test_azure.py` and `backend/tests/unit/infrastructure/storage/test_gcs.py`,
  `test_azure.py` — the same for GCS and Azure, plus signing without a private key (GCS, with a mock) and other accounts (Azure).
- `backend/tests/unit/infrastructure/storage/test_filenames.py` — the names of stored objects.

All of them use local servers over HTTP and fake credentials: moto for S3, and two containers, fake-gcs-server for GCS and
Azurite for Azure. Azurite checks signatures and expiry. Moto and fake-gcs-server don't, so for S3 and GCS the tests check the
signing parameters of the URL instead. Nothing has been tried against the real clouds.

Run with (from `backend/`):

```
pytest tests/unit -q                                                                    # no Docker needed
pytest tests/integration/storage tests/contract/test_storage_service.py -q              # needs Docker
```

## Story references

- STORY-005 — `IStorageService`/`LocalFsStorage`/`StorageFactory` foundational implementation.
- STORY-046 — `S3Storage` and the storage contract tests.
- STORY-047 — `GcsStorage` and `AzureBlobStorage`.
