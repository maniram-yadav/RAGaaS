# Document upload endpoint

## Overview

Exposes the first HTTP surface over the ingestion domain: `POST /api/documents/upload` plus the basic
CRUD surface (`GET /api/documents`, `GET /api/documents/{id}`, `DELETE /api/documents/{id}`) from plan
§7. Implements STORY-010 on top of STORY-009's `Document`/`IDocumentRepository` and STORY-005's
`IStorageService`: an uploaded file is validated (extension allow-list + a magic-byte content sniff),
persisted through the active `IStorageService`, and recorded as a `Document` row via the active
`IDocumentRepository`. The response carries `DocumentStatus.UPLOADED`; the endpoint then leaves processing to
the background task it queued (STORY-015, see [chunking-pipeline.md](chunking-pipeline.md)).

## Interfaces / contracts

- `app.api.documents` — the FastAPI router (`prefix="/api/documents"`), depending only on
  `IStorageService`/`IDocumentRepository`/`IVectorStore` (resolved via `StorageFactory`/`RepositoryFactory`/
  `VectorStoreFactory`) and `ConfigService` — never a concrete implementation (Dependency Inversion).
  - `POST /upload` — multipart upload; 201 with a `DocumentResponse` on success, `415` for a
    disallowed/mismatched file type, `413` for an oversized file, `402` if the plan's
    [document quota](quota-enforcement.md) is used up. Queues `process_document`; if the broker
    is unreachable the document is returned with status `failed`.
  - `GET ""` — lists documents scoped to the caller's org.
  - `GET /{document_id}` — 404s (never leaking existence) for a document outside the caller's org.
  - `DELETE /{document_id}` — deletes the document's vectors, stored file and metadata row, see
    [Deleting a document](#deleting-a-document); 404s the same way as `GET`.
  - All routes are auth-gated via `get_current_user` (STORY-006).
- `app.domain.ingestion.upload_validation.validate_upload` — pure domain-layer function (no FastAPI
  dependency): validates extension against an allow-list, size against a max, and sniffs file content
  against its claimed extension via `_EXTENSION_SNIFFERS`, a registry dict keyed by extension
  (Open/Closed — a new extension's sniff rule is one new entry, never a branch).
- `app.domain.ingestion.errors.UnsupportedFileTypeError` / `FileTooLargeError` — new domain errors
  raised by `validate_upload` and translated to `415`/`413` in the router.
- `app.core.repository_factory` — extended with `DOCUMENT_REPOSITORY_REGISTRY` /
  `register_document_repository` / `RepositoryFactory.get_document_repository()`, mirroring the existing
  `IUserRepository` registry exactly (Open/Closed: a new DB backend for documents is one new
  self-registering module + one registry entry, never a branch in `RepositoryFactory`).
  `app.infrastructure.db.postgres.document_repository` self-registers `"postgres"` on import.
- `app.maintenance.orphaned_vectors` — operator command, see
  [Cleaning up vectors of deleted documents](#cleaning-up-vectors-of-deleted-documents).

### Deleting a document

The order is deliberate: the row goes last, so a document whose vectors may still exist is always still listed.

| Step | If it fails |
|---|---|
| 1. Set the status to `deleting` | `500`; nothing changed |
| 2. Delete the vectors | `503`; the document is listed as `deleting` and may still be quoted by chat |
| 3. Delete the stored file (already gone is fine) | `500`; listed as `deleting`, no longer searchable |
| 4. Delete the row | `500`; listed as `deleting`, no longer searchable, file gone |

- After any failure, the same `DELETE` request can be repeated. Nothing retries it automatically, and `deleting`
  can't be undone.
- `deleting` also stops a worker that is still processing the document, see
  [chunking pipeline](chunking-pipeline.md#behaviour-worth-knowing).
- Answers already stored in conversations keep what they quoted.

### Cleaning up vectors of deleted documents

Documents deleted before this was fixed left their vectors behind. From `backend/`, for one organization at a time:

```
python -m app.maintenance.orphaned_vectors --org-id ORG            # only report
python -m app.maintenance.orphaned_vectors --org-id ORG --delete   # report, then remove
```

- It uses the database and vector store the environment is configured for. **Check the report first:** pointed at the
  wrong database, it would take every document for deleted.
- It compares the organization's documents in the vector store with those in the database, and never touches
  another organization's. It can be repeated, also after a failure or while the app is running.
- A user without an organization is their own: pass their user id. This lists every id to check:
  `SELECT coalesce(org_id, id::text) FROM users UNION SELECT org_id FROM documents;`

## Config knobs

- `system_config.ingestion.max_upload_size_bytes` (default `20971520`, 20 MiB) — max accepted upload
  size.
- `system_config.ingestion.allowed_extensions` (default `[".txt", ".pdf", ".docx", ".xlsx", ".csv"]`) —
  allow-listed extensions.
- `.env.example` fallback: `INGESTION_MAX_UPLOAD_SIZE_BYTES`, `INGESTION_ALLOWED_EXTENSIONS`.

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

- `backend/tests/unit/domain/ingestion/test_upload_validation.py` — extension parsing, accepts
  well-formed text/PDF/docx content, rejects a disallowed extension, rejects no-extension filenames,
  rejects content that doesn't match its claimed extension, rejects an oversized file (and accepts one
  exactly at the limit), case-insensitive extension matching.
- `backend/tests/unit/core/test_repository_factory.py` — extended with the document-repository half of
  the registry: postgres registered by default, registration is purely additive, dispatch by active
  backend, and a clear `ValueError` for an unregistered backend.
- `backend/tests/integration/documents/test_upload_endpoint.py` — `httpx.AsyncClient` against a running
  FastAPI test app (real Postgres via testcontainers): upload → `GET /{id}` round trip, a disallowed
  file type and content/extension mismatch both 415, an oversized file 413s, an unauthenticated upload
  is rejected, `GET ""` is scoped to the caller, another user's document 404s on both `GET` and
  `DELETE` (never leaking existence), delete-then-get 404s, and an unknown document id 404s.
- `backend/tests/e2e/test_document_deletion.py` — deletion over in-memory fakes: what is removed, a failure and
  retry at each step, cross-org 404, and deletes racing with the worker.
- `backend/tests/integration/chat/test_chat_flow.py` — over real Postgres and Qdrant: a deleted document is no longer
  retrieved or cited, also when deleted during processing, and the cleanup removes only the chosen org's orphans.
- `backend/tests/unit/maintenance/test_orphaned_vectors.py` — the cleanup reports first, needs an org, is repeatable.

Run with (from `backend/`):

```
pytest tests/unit tests/e2e -q   # no external dependencies
pytest tests/integration -q   # requires Docker (testcontainers spins up postgres:16-alpine)
```

## Story references

- STORY-010 — `POST /api/documents/upload` + `GET`/`GET {id}`/`DELETE` CRUD surface,
  `validate_upload`, and the `IDocumentRepository` half of `RepositoryFactory`. Later fixed, outside the backlog, to
  delete vectors too; the cleanup command came with that fix.
- STORY-015 — enqueues background processing after a successful upload.
- STORY-056 — the `402` if the document quota is used up.
