"""The `storage` domain module: `IStorageService`, the file-storage abstraction.

Concrete implementations (`LocalFsStorage`, `S3Storage`, and later
`GcsStorage`/`AzureBlobStorage` in STORY-047) live in `app.infrastructure.storage`.
Business logic and API routers depend on `IStorageService` only, resolved via
`app.core.storage_factory.StorageFactory` (Dependency Inversion).
"""
