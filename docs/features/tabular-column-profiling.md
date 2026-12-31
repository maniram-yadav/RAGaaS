# Tabular column profiling

## Overview

Stores a semantic profile of every column of an uploaded spreadsheet: its type, sample values and a
description of what it means, written by the configured LLM. Implements the column profiler of plan §4.2/§6.
[Column selection](tabular-column-selection.md) uses the profiles to find the columns that answer a question.

## Interfaces / contracts

In `app.domain.processing`:

- `TabularColumnProfile` — `id`, `document_id`, `table_name`, `column_name`, `dtype`, `description`,
  `sample_values`. `table_name` is an addition to plan §6: the sheet of a workbook, or `None` for a CSV.
  It is needed because column names are only unique within a table. `table_name`, `column_name`, `dtype`
  and `sample_values` are the values from `Document.schema_json`
  ([document-loaders.md](document-loaders.md)), unchanged.
- `ITabularProfileRepository`:
  - `bulk_create(document_id, org_id, profiles)` — stores `profiles` as the document's only ones. An
    empty list removes them all. Raises `DocumentNotFoundError` if the org has no such document or it is
    being deleted, and `ValueError` if a profile belongs to another document.
  - `get_by_document(document_id, org_id)` — the profiles in the order given to `bulk_create`, or an
    empty list if the org has no such document.

Rules every implementation must keep:

- **Tenant isolation:** another org's document behaves exactly like a missing one.
- **Atomic replacement:** a retried background task leaves no duplicate or outdated profiles, and a
  failed call leaves the earlier ones in place.
- **Deleting a document deletes its profiles.**

In `app.infrastructure.db.postgres`: `PostgresTabularProfileRepository`, `TabularColumnProfileModel` and
Alembic migration `0005_create_tabular_column_profiles` (after `0004`).

- `bulk_create` locks the document's row, so concurrent runs replace the profiles one after the other.
- The table has a `position` column, which keeps the order and isn't part of the entity.
- `(document_id, table_name, column_name)` is unique, also when `table_name` is null
  (`NULLS NOT DISTINCT`, Postgres 15 or later). The index holds `md5(column_name)` instead of the name,
  because Postgres limits an index entry to about 2,700 bytes and a column name can be longer.
- The table has no `org_id`; both methods check the org on `documents`.

It is resolved with `RepositoryFactory.get_tabular_profile_repository()`; another backend registers
itself with `register_tabular_profile_repository(name)`.

### Creating the profiles

- `ColumnProfilerService(llm_provider, profile_repository).profile(document)`, in
  `app.domain.processing.column_profiler` — describes every column of every table in `Document.schema_json`
  and stores the profiles. Import it from that module: re-exporting it from `app.domain.processing` would be
  an import cycle with `app.domain.generation`.
- `app.workers.tabular_tasks.profile_columns(document_id)` — the Celery task running it, with the usual
  `RETRY_KWARGS` / `DeadLetterTask`.
- `TabularProcessingPipeline.load()` queues that task through its `queue_follow_ups` argument, after storing the
  schema and the rows. If queueing fails, `process_document` is retried and the document isn't `ready`.
- `InvalidColumnDescriptionsError` — the LLM's answers were unusable.

How it behaves:

- **Prompt:** one LLM call describes up to 20 columns of one table. It contains the file name, the table name,
  and the columns' names, types, sample values and sample rows. All file content is JSON-encoded on single lines, and
  the model is told to ignore instructions in it.
- **Answer:** a JSON object from column number to description. It is only accepted if it has a non-blank text for
  exactly the columns asked for. Otherwise the same prompt is sent once more, then the run fails.
- **Failure:** nothing is stored unless all columns are described, so there are no partial or made-up
  descriptions, and the profiles of an earlier run remain. The task is retried, then dead-lettered.
- **`ready` doesn't mean profiled.** Profiling runs after ingestion and never changes `Document.status`. A
  `ready` spreadsheet has no profiles while profiling is pending or if it failed for good, so readers must handle
  an empty `get_by_document`. Queueing `profile_columns` again repairs a failed one.
- **Privacy:** sample cells are sent to the LLM provider unmasked.
- Spreadsheets uploaded before STORY-028 have no profiles until `profile_columns` is queued for them.

## Config knobs

None added. It uses the `POSTGRES_*` variables and `system_config.db.active` like the other
repositories, `system_config.llm.*` and `OPENAI_API_KEY` for the LLM, and the `WORKER_*` variables for retries.
`llm.max_tokens` is not used: the output limit is 100 tokens per column. See [docs/reference/configuration.md](../reference/configuration.md).

## Testing

From `backend/`:

- `pytest tests/unit/domain/processing/test_column_profile.py tests/unit/core/test_repository_factory.py -q`
  — entity fields, interface shape, factory registration.
- `pytest tests/integration/db/postgres/test_tabular_profile_repository.py -q` (needs Docker) — round
  trip of profiles built from real CSV and XLSX schemas, equal column names on two sheets, repeated and
  concurrent `bulk_create`, rollback, long column names, isolation between orgs, cascade delete.
- `pytest tests/integration/db/postgres/test_tabular_profile_migration.py -q` (needs Docker) — the
  migrated table matches the ORM model; downgrade and re-upgrade work.
- `pytest tests/unit/domain/processing/test_column_profiler.py tests/unit/workers/test_tabular_tasks.py -q` —
  with a mocked LLM: the prompt, batches, mapping of answers, unusable answers, failures, deleted documents.
- `pytest tests/e2e/test_document_processing.py -q`, and with Docker
  `pytest tests/integration/documents/test_upload_processing.py -q` — upload to stored profiles through a real
  worker, including a workbook with two sheets. The LLM is a fake that only knows the prompt.

No test calls a real LLM, so the quality of the descriptions has to be checked by hand.

## Story references

- STORY-027 — the entity, the repository and the table.
- STORY-028 — `ColumnProfilerService` and the `profile_columns` task.
- STORY-045 — the MongoDB implementation and the contract tests of both, see [mongodb-backend.md](mongodb-backend.md).
