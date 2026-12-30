# Tabular column profiling

## Overview

Stores a semantic profile of every column of an uploaded spreadsheet: its type, sample values and a
description of what it means. Implements the persistence of `TabularColumnProfile` (plan §4.2/§6), which
column selection will use to find the columns that answer a question. Nothing creates profiles yet;
generating the descriptions is STORY-028.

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

## Config knobs

None added. It uses the `POSTGRES_*` variables and `system_config.db.active` like the other
repositories; see [docs/reference/configuration.md](../reference/configuration.md).

## Testing

From `backend/`:

- `pytest tests/unit/domain/processing/test_column_profile.py tests/unit/core/test_repository_factory.py -q`
  — entity fields, interface shape, factory registration.
- `pytest tests/integration/db/postgres/test_tabular_profile_repository.py -q` (needs Docker) — round
  trip of profiles built from real CSV and XLSX schemas, equal column names on two sheets, repeated and
  concurrent `bulk_create`, rollback, long column names, isolation between orgs, cascade delete.
- `pytest tests/integration/db/postgres/test_tabular_profile_migration.py -q` (needs Docker) — the
  migrated table matches the ORM model; downgrade and re-upgrade work.

## Story references

- STORY-027 — everything above.
