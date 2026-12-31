# Tabular store

## Overview

Stores every row of an uploaded spreadsheet, typed and complete, and answers filtered lookups and aggregations over
them. Implements the `tabular_store` of plan §4.2. `Document.schema_json` only describes a table with a few samples;
the [answer modes](tabular-answer-modes.md) read the actual data from here.

## Interfaces / contracts

In `app.domain.processing`:

- `ITabularStore`:
  - `store_rows(document_id, org_id, table_name, rows)` — stores `rows` as the table's only ones. `rows` is any
    iterable of column name → JSON value; it is read once, in batches. Raises `DocumentNotFoundError` if the org has no
    such document or it is being deleted.
  - `query_rows(document_id, org_id, table_name, filters=(), aggregation=None)` — the rows matching all filters, in
    the order of the file. With an aggregation, one row keyed by the function: `[{"sum": 12.5}]`.
  - `get_rows(document_id, org_id, table_name, row_indexes)` — the rows at these positions of the file, counted from 0, as
    a dict by position.
- `RowFilter(column, operator, value)` with `FilterOperator`: `EQ`, `NE`, `LT`, `LTE`, `GT`, `GTE`.
- `Aggregation(function, column)` with `AggregateFunction`: `SUM`, `AVG`, `COUNT`. Only `COUNT` works without a column.

`table_name` is the name in the schema: the sheet, or `None` for a CSV (not "any table").

In `app.domain.ingestion.loaders`: `TabularTable` holds one parsed table, and `RawDocument.tables` holds all of them
(`None` for other file types). `TabularTable.rows()` yields the rows in the form `store_rows` takes, under exactly the
column names of the schema.

`TabularProcessingPipeline` ([chunking-pipeline.md](chunking-pipeline.md)) stores the schema, then the rows, then
queues column profiling and row indexing. A document is therefore only `ready` once its rows are stored. Resolve the store with
`RepositoryFactory.get_tabular_store()`; another backend registers itself with `register_tabular_store(name)`.

### Rules every implementation must keep

- **Tenant isolation:** another org's document behaves exactly like a missing one: no rows, `count` 0, `sum` `None`.
- **Atomic replacement:** a retried or repeated task leaves no duplicates, a failed one keeps the table's earlier rows,
  and other tables of the document aren't touched. Several tables are stored one by one, so a document that isn't
  `ready` may have only some of them.
- **Deleting a document deletes its rows.**

### Values and queries

- Numbers and booleans keep their type and text is complete. Dates and times are ISO strings as in the schema, and
  durations are text. Blank cells, NaN and infinity are `null`.
- Filters compare values of the same kind: the number 5 doesn't match the text "5". Text is case-sensitive.
- Dates are compared as text, so use ISO strings and a half-open range: `GTE "2024-03-01"` and `LT "2024-04-01"`. A
  stored date includes its time (`2024-03-01T00:00:00`), so `EQ "2024-03-01"` doesn't match it.
- `EQ None` finds blank cells. `NE` includes them; the ordering operators never do.
- `SUM` and `AVG` skip cells that aren't numbers, and give `None` if there are none. `COUNT` of a column counts its
  non-blank cells.
- A column the table doesn't have isn't an error; it counts as blank in every row.
- The keys of a returned row are in no particular order. Use the schema's column order for display.
- `query_rows` has no limit: without filters or an aggregation it loads the whole table into memory.

### Postgres implementation

`PostgresTabularStore`, `TabularRowModel` and Alembic migration `0006_create_tabular_rows` (after `0005`), in
`app.infrastructure.db.postgres`.

- One table, `tabular_rows(document_id, table_name, row_index, data JSONB)`, with `ON DELETE CASCADE` to `documents`.
  `(document_id, table_name, row_index)` is unique, also for a null `table_name` (`NULLS NOT DISTINCT`, Postgres 15 or
  later). There is no `org_id` column; every query checks the org on `documents`.
- Column names and filter values are only sent as bound parameters.
- Rows are inserted in batches of 2,000 (`INSERT_BATCH_SIZE`) in one transaction. 900,000 rows of three columns took
  2 to 3 minutes on a developer machine, during which the worker process handles no other task.
- An advisory lock per document makes concurrent runs store one after the other.
- A delete request isn't blocked while rows are being stored: it can mark the document `deleting` at once. The store
  checks for that after every batch, and then gives up and rolls back.

### Design tradeoff, for the ADR (STORY-066)

| Option | For | Against |
|---|---|---|
| **One JSONB table (chosen)** | No DDL at runtime; one migration; cascade delete; any column name works | Column names are repeated in every row; no column types or statistics; every query reads all rows of the table |
| A Postgres table per dataset | Native types, smaller, can be indexed per column | DDL built from user input, in a worker; thousands of tables; deletion and migrations need own code |
| Parquet in object storage | Smallest; fast to load into pandas | Filters run in the application; no transaction or cascade with the document |

Because all access goes through `ITabularStore`, changing this later means one new implementation.

## Config knobs

None added. The backend follows `system_config.db.active` and uses the `POSTGRES_*` variables like the repositories. See
[docs/reference/configuration.md](../reference/configuration.md).

## Testing

From `backend/`:

- `pytest tests/unit/domain/processing/test_tabular_store.py tests/unit/domain/processing/test_tabular_pipeline.py tests/unit/domain/ingestion/loaders tests/unit/workers/test_ingestion_tasks.py -q`
  — interface shape and validation, order of the pipeline's steps, complete and typed rows, `ready` only after storing.
- `pytest tests/integration/db/postgres/test_tabular_store.py -q` (needs Docker) — filters and aggregations over the
  sample CSV, several batches, value types, sheets with equal columns, repeated, concurrent and failed runs, hostile
  names and values, isolation between orgs, deletion before, during and after storing.
- `pytest tests/integration/db/postgres/test_tabular_store_migration.py -q` (needs Docker) — the migrated table matches
  the ORM model; downgrade and re-upgrade work.
- `pytest tests/integration/documents/test_upload_processing.py -q` (needs Docker) — upload through a real worker to
  queryable rows, processing twice, deletion.

## Story references

- STORY-029 — `ITabularStore`, `PostgresTabularStore`, `RawDocument.tables`.
- STORY-032 — `ITabularStore.get_rows`.
- STORY-045 — the MongoDB implementation and the contract tests of both, see [mongodb-backend.md](mongodb-backend.md).
