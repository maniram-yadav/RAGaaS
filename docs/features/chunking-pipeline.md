# Chunking pipeline

## Overview

Turns an uploaded text/PDF/DOCX file into clean, page-aware text chunks in the background, implementing
plan §4.2 (Processing Module) and the Template Method entry of plan §5. `POST /api/documents/upload`
queues the `ingestion.process_document` Celery task, which runs the shared extract → transform → load
skeleton and moves `Document.status` from `uploaded` through `processing` to `ready`, or to `failed`.
**Chunks are not stored yet:** `TextProcessingPipeline.load()` is a logging stub until STORY-018 embeds and
upserts them, so until then `ready` means "successfully chunked", not "searchable".

## Interfaces / contracts

- `app.domain.processing.BaseProcessingPipeline[TransformedT]` — Template Method. `run(document)` fixes the
  order; `extract()` is shared (reads bytes via `IStorageService`, parses them with the `LoaderFactory`
  loader for the file type); `transform()` and `load()` are the abstract hooks. `load()` must be idempotent.
- `TextProcessingPipeline` — `transform()` cleans and splits with LangChain's
  `RecursiveCharacterTextSplitter`. PDF pages are split independently, so every chunk has exactly one
  `page` for citations and no overlap crosses a page break.
- `DocumentChunk` — `document_id`, `org_id`, `index`, `content`, `source`, `page` (PDF only), and a
  deterministic `id` (UUIDv5 of document id + index), so reprocessing overwrites instead of duplicating.
- `ChunkingConfig` / `ChunkingSettings` — validated size/overlap, with per-file-type lookup;
  `InvalidChunkingConfigError` unless `0 <= overlap < size`.
- `app.domain.processing.cleaning.clean_text` — runs the ordered `CLEANING_STEPS`: normalize line breaks,
  drop control characters, collapse spaces, collapse blank lines, trim. A new rule is one new entry.
- `app.workers.ingestion_tasks.process_document(document_id)` — follows STORY-014's `RETRY_KWARGS` /
  `DeadLetterTask` conventions. The document stays `processing` during retries; `ProcessDocumentTask`
  marks it `failed` after the terminal failure. Unsupported file types and invalid chunking config are not
  retried. A document deleted while queued is skipped.
- `app.workers.async_bridge.run_async` — how synchronous tasks call async code: one long-lived event loop
  per worker process, because pooled asyncpg/Motor connections are bound to the loop that opened them.
- `app.workers.celery_app.TASK_MODULES` — modules a worker imports at startup. A new task module is one
  new entry.
- `app.api.documents.get_document_processing_enqueuer` — FastAPI dependency returning
  `process_document.delay`; override it in tests to avoid needing a broker.

### Behaviour worth knowing

- If the broker is unreachable, the upload still returns 201 but with `status: "failed"`.
- `.xlsx`/`.csv` uploads are accepted but end up `failed`: they have no loader until STORY-026. That story
  must also give them their own pipeline, or they would be treated as plain text.
- A document with no extractable text (e.g. a scanned PDF) becomes `ready` with zero chunks and a
  worker warning.

## Config knobs

- `system_config.ingestion.chunking.chunk_size` (default `1000` characters)
- `system_config.ingestion.chunking.chunk_overlap` (default `200` characters)
- `system_config.ingestion.chunking.by_file_type.<ext>` — per-type override, keyed without the dot (`pdf`)
- `INGESTION_CHUNK_SIZE`, `INGESTION_CHUNK_OVERLAP` — env fallbacks for the two defaults

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

Run from `backend/`:

```
pytest tests/unit tests/e2e -q                                     # no external services
pytest tests/integration/documents/test_upload_processing.py -q   # requires Docker
```

- `tests/unit/domain/processing/` — exact chunk count/size/overlap, per-type config, the `.txt`/`.pdf`/
  `.docx` loader fixtures, page numbers, cleaning, step order.
- `tests/unit/workers/test_ingestion_tasks.py`, `test_async_bridge.py` — status transitions, retry,
  terminal failure and dead-lettering, unsupported type, deleted document, config fallback.
- `tests/e2e/test_document_processing.py` — upload → `ready` for all three types through the real endpoint
  and a real embedded worker on an in-memory broker; also enqueue-once, rejected upload, broker down.
- `tests/integration/documents/test_upload_processing.py` — the same flow over real Redis and Postgres.

To run a worker locally: `celery -A app.workers.celery_app worker` (from `backend/`).

## Story references

- STORY-015 — `BaseProcessingPipeline`, `TextProcessingPipeline`, `process_document`, upload wiring.
