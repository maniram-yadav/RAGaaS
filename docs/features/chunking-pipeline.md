# Chunking pipeline (upload to searchable vectors)

## Overview

Turns an uploaded text/PDF/DOCX file into clean, page-aware text chunks in the background, embeds them and
stores them in the vector store, implementing plan §4.2 (Processing Module) and the Template Method entry of plan §5. `POST /api/documents/upload`
queues the `ingestion.process_document` Celery task, which runs the shared extract → transform → load
skeleton and moves `Document.status` from `uploaded` through `processing` to `ready`, or to `failed`.
For text, PDF and DOCX, `ready` means the chunks are stored and searchable. Spreadsheets take a separate pipeline that
stores their schema and rows. The embedding and vector store interfaces are
described in [embeddings-and-vectorstore.md](embeddings-and-vectorstore.md).

## Interfaces / contracts

- `app.domain.processing.BaseProcessingPipeline[TransformedT]` — Template Method. `run(document)` fixes the
  order; `extract()` is shared (reads bytes via `IStorageService`, parses them with the `LoaderFactory`
  loader for the file type); `transform()` and `load()` are the abstract hooks. `load()` must be idempotent.
- `TextProcessingPipeline` — `transform()` cleans and splits with LangChain's
  `RecursiveCharacterTextSplitter`. PDF pages are split independently, so every chunk has exactly one
  `page` for citations and no overlap crosses a page break. `load()` embeds the chunks with
  `IEmbeddingProvider.embed_documents`, deletes the document's old vectors, then calls `IVectorStore.upsert`.
  Both collaborators are constructor arguments; the worker resolves them through their factories.
- `TabularProcessingPipeline` (STORY-026) — for `.xlsx`/`.csv`. `transform()` returns the loader's
  [schema](document-loaders.md#the-tabular-schema) and tables as a `TabularContent`. `load()` stores the schema as
  `Document.schema_json` through `IDocumentRepository.update_schema`, then every table's rows in the
  [tabular store](tabular-store.md), then queues [column profiling](tabular-column-profiling.md) and
  [row indexing](tabular-answer-modes.md#indexing). It needs no embedding provider or vector store itself.
- `app.workers.ingestion_tasks._PIPELINE_BUILDERS` — file types that don't use the text pipeline. Another pipeline
  is one new entry.
- `DocumentChunk` — `document_id`, `org_id`, `index`, `content`, `source`, `page` (PDF only), and a
  deterministic `id` (UUIDv5 of document id + index), so reprocessing overwrites instead of duplicating.
- `ChunkingConfig` / `ChunkingSettings` — validated size/overlap, with per-file-type lookup;
  `InvalidChunkingConfigError` unless `0 <= overlap < size`.
- `app.domain.processing.cleaning.clean_text` — runs the ordered `CLEANING_STEPS`: normalize line breaks,
  drop control characters, collapse spaces, collapse blank lines, trim. A new rule is one new entry.
- `app.workers.ingestion_tasks.process_document(document_id)` — follows STORY-014's `RETRY_KWARGS` /
  `DeadLetterTask` conventions. The document stays `processing` during retries; `ProcessDocumentTask`
  marks it `failed` and stores an `error_reason` after the terminal failure. Unsupported file types, invalid
  chunking config and `VectorDimensionMismatchError` are not retried. A document deleted while queued is
  skipped.
- `app.workers.ingestion_tasks.delete_document_vectors(document_id, org_id)` — retried removal of a deleted
  document's vectors, queued only if `process_document` could not remove them itself.
- `app.workers.ingestion_tasks.index_table_rows(document_id, org_id)` — makes a spreadsheet's rows
  [searchable by meaning](tabular-answer-modes.md#indexing), without touching the status.
- `app.workers.async_bridge.run_async` — how synchronous tasks call async code: one long-lived event loop
  per worker process, because pooled asyncpg/Motor connections are bound to the loop that opened them.
- `app.workers.celery_app.TASK_MODULES` — modules a worker imports at startup. A new task module is one
  new entry.
- `app.api.documents.get_document_processing_enqueuer` — FastAPI dependency returning
  `process_document.delay`; override it in tests to avoid needing a broker.

### Behaviour worth knowing

- If the broker is unreachable, the upload still returns 201 but with `status: "failed"`.
- `Document.error_reason` keeps the message of errors known to be safe to store (embedding, vector store,
  file type, chunking config). For any other error only the type is kept, because its message could hold a
  connection string or document text; the worker log has the details. The next status change clears it. The
  API does not return it yet.
- Embedding happens before the old vectors are deleted, so an embedding failure during reprocessing keeps
  the old ones. If storing fails, the document can be left with no vectors, or only some of them, until it is
  reprocessed.
- Documents marked `ready` before STORY-018 have no vectors and must be reprocessed.
- **Deleting during processing leaves no vectors.** [Deletion](document-upload.md#deleting-a-document) sets the status
  to `deleting` before it removes vectors, and `update_status` then refuses any other status. So vectors stored
  before that mark are removed by the delete request. After it, the worker can't reach `ready`, notices, and removes
  what it stored.
- Until the worker notices, usually moments later, a deleted document's chunks can briefly be searchable. They stay
  until the [cleanup](document-upload.md#cleaning-up-vectors-of-deleted-documents) is run if the worker process dies
  in that moment, if the database can't be read then, or if both the vector store and the broker are down.
- **A `ready` spreadsheet can't answer questions in chat yet.** Its schema and rows are stored and its rows are indexed
  soon after, but chat only uses them from STORY-033 on. Spreadsheets uploaded before STORY-026 are `failed` and must be uploaded again. Those
  processed before STORY-029 are `ready` without rows until `process_document` is queued for them again.
- A document with no extractable text (e.g. a scanned PDF) becomes `ready` with zero chunks and a
  worker warning.

## Config knobs

- `system_config.ingestion.chunking.chunk_size` (default `1000` characters)
- `system_config.ingestion.chunking.chunk_overlap` (default `200` characters)
- `system_config.ingestion.chunking.by_file_type.<ext>` — per-type override, keyed without the dot (`pdf`)
- `INGESTION_CHUNK_SIZE`, `INGESTION_CHUNK_OVERLAP` — env fallbacks for the two defaults
- The embedding provider and vector store keys listed in
  [embeddings-and-vectorstore.md](embeddings-and-vectorstore.md#config-knobs)

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

Run from `backend/`:

```
pytest tests/unit tests/e2e -q                                     # no external services
pytest tests/integration/documents/test_upload_processing.py -q   # requires Docker
```

- `tests/unit/domain/processing/` — exact chunk count/size/overlap, per-type config, the `.txt`/`.pdf`/
  `.docx` loader fixtures, page numbers, cleaning, step order, embedding and storing, stale chunk removal.
- `tests/unit/domain/processing/test_tabular_pipeline.py` — storing and replacing a schema and rows, deleted document.
- `tests/unit/workers/test_ingestion_tasks.py`, `test_async_bridge.py` — status transitions, retry,
  terminal failure and dead-lettering, error reasons, unsupported type, deletion before and during processing,
  config fallback.
- `tests/e2e/test_document_processing.py` — upload → `ready` for all five types through the real endpoint
  and a real embedded worker on an in-memory broker; also enqueue-once, rejected upload, broker down.
- `tests/integration/documents/test_upload_processing.py` — the same flow over real Redis, Postgres and Qdrant
  with a fake embedding provider: a `.txt` upload is found in Qdrant by its own text with the right metadata,
  and an embedding failure ends `failed` with its reason after all retries.

To run a worker locally: `celery -A app.workers.celery_app worker` (from `backend/`).

## Story references

- STORY-015 — `BaseProcessingPipeline`, `TextProcessingPipeline`, `process_document`, upload wiring.
- STORY-018 — `TextProcessingPipeline.load()` embeds and stores chunks; `Document.error_reason`.
- STORY-026 — `TabularProcessingPipeline` and the pipeline choice per file type.
- STORY-029 — `TabularProcessingPipeline` stores the rows too.
- STORY-032 — `index_table_rows`.
- Fix outside the backlog — no vectors are left when a document is deleted during processing.
