# MongoDB backend

## Overview

A second implementation of every repository interface and of the tabular store, on MongoDB through Motor. Setting
`system_config.db.active` to `mongo` moves users, documents, conversations, column profiles and spreadsheet rows there
without any other change. Implements the DB strategy of plan §4.9. The same contract tests run against both backends.

## Interfaces / contracts

No interface was added or changed. In `app.infrastructure.db.mongo`, each registered as `"mongo"` in
`app.core.repository_factory`:

| Class | Interface | Described in |
|---|---|---|
| `MongoUserRepository` | `IUserRepository` | [user-repository.md](user-repository.md) |
| `MongoDocumentRepository` | `IDocumentRepository` | [document-model-repository.md](document-model-repository.md) |
| `MongoConversationRepository` | `IConversationRepository` | [conversation-repository.md](conversation-repository.md) |
| `MongoTabularProfileRepository` | `ITabularProfileRepository` | [tabular-column-profiling.md](tabular-column-profiling.md) |
| `MongoTabularStore` | `ITabularStore` | [tabular-store.md](tabular-store.md) |
| `MongoAdminAuditLogRepository` | `IAdminAuditLogRepository` | [admin-config.md](admin-config.md) |
| `MongoPlanRepository` | `IPlanRepository` | [billing-plans.md](billing-plans.md) |
| `MongoSubscriptionRepository` | `ISubscriptionRepository` | [subscriptions-and-invoices.md](subscriptions-and-invoices.md) |
| `MongoInvoiceRepository` | `IInvoiceRepository` | [subscriptions-and-invoices.md](subscriptions-and-invoices.md) |

They share `MongoConnection` (`connection.py`; `get_mongo_connection()` is the process-wide one), which creates the
indexes before the first use. There are no migrations. MongoDB 5 or later is needed; `docker-compose.yml` has 7.

### Atomicity without transactions

MongoDB has multi-document transactions only on a replica set, and the server in `docker-compose.yml` is a standalone
one. So the backend doesn't use them, and relies on a change of one document being atomic:

- **Status and schema:** `update_status` and `update_schema` check and write in one `find_one_and_update`.
- **Replacing profiles or rows** (`RecordSets` in `record_sets.py`): a run writes its records under a new run id, which
  nobody reads. One update of the document then makes that run the current one and checks that the document isn't being
  deleted. The replaced records are deleted afterwards. Readers check that the run they read is still the current one,
  and read again if not.
- **Concurrent runs:** the one that finishes first makes the others give up without an error, as if they had run
  before it. In Postgres they run one after the other.
- **Deleting a document:** marks it `deleting`, deletes its profiles and rows, and then the document. If a step fails,
  the document is still listed and the delete can be repeated. A run that is still writing notices after its current
  batch and removes its own records.
- **Deleting a conversation:** hides it, deletes its messages, and then the conversation. `add_message` checks after
  writing that the conversation still exists, and removes the message if not.
- **Invoices** are kept inside the record of their subscription, so one update checks the subscription and writes.

Limits:

- A worker killed while storing leaves records that are never read. The next replacement of the same table, or deleting
  the document, removes them.
- If a process is killed in the instant between writing a record and noticing that its document or conversation was just
  deleted, that record stays in the database. No method returns it, but nothing removes it either.
- If `add_message` fails between its two writes, the conversation's `updated_at` has changed without a new message.

### Differences from Postgres

| | Postgres | MongoDB |
|---|---|---|
| Times | microseconds | milliseconds; messages of a conversation are at least 1 ms apart, so their order is kept |
| References to users | `uploaded_by` and `user_id` must exist, and such a user can't be deleted | not checked |
| Length of names, titles and similar text | limited by the column | not limited |
| Plan of a subscription | must exist | not checked |
| Two profiles of one column | `IntegrityError` | `ValueError` |
| Size of one record | up to 255 MB for a row | 16 MB, for a row, a message and a document with its schema; larger ones fail |
| Whole numbers in rows | any size | up to 34 digits; larger ones are refused with `ValueError` |
| Floats from 1e16 in rows | returned as `int` | returned as `float` |

Switching doesn't copy any data: users have to sign up again, plans have to be
[seeded](billing-plans.md#seeding), and documents, subscriptions and invoices of the other backend aren't listed. Vectors
and files don't follow `db.active`, so those of the other backend's documents stay where they are.

### Storage format

- Free-form JSON (`schema_json`, `sample_values`, `sources_json`, `masked_entities_json`, `quotas_json`) is stored as JSON
  text, because BSON has no whole numbers beyond 64 bits and gives keys like `$ref` a meaning.
- A row is `{document_id, run, row_index, data}`. Column names in `data` have the prefix `_`, for the same reason.
- Floats in rows are stored as decimals, so that sums are exact as in Postgres (0.1 + 0.2 = 0.3).
- On a developer machine, storing 900,000 rows of three columns took about 85 seconds, a filtered sum 2.5 seconds, and
  deleting them 14 seconds.

## Config knobs

None added.

- `system_config.db.active` (`postgres` | `mongo`), with `DB_ACTIVE` as the fallback. See
  [Config service](config-service.md#runtime-switching) for when a change applies.
- `MONGO_URI`, `MONGO_DB` — the server and database that also hold `system_config`.

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

From `backend/`; all but the unit tests need Docker:

- `pytest tests/contract -q` — one class of tests per interface, run against a real Postgres and a real standalone
  MongoDB. `test_backend_switch.py` switches `db.active` in a real `system_config` collection, for all five interfaces
  and through the API (signup, upload, processing, deletion).
- `pytest tests/integration/db/mongo -q` — what happens if a step fails, a worker is killed, or a delete comes at the
  worst moment.
- `pytest tests/unit/infrastructure/db/mongo tests/unit/core/test_repository_factory.py -q` — conversion of values, and
  registration.

To add a backend: implement the nine interfaces, list the modules in `repository_factory.py`, and add a `Backend`
subclass with its mixin to `tests/contract/backends.py` and a subclass per contract.

## Story references

- STORY-045 — everything above, except:
- STORY-050 — `MongoAdminAuditLogRepository`.
- STORY-052 — `MongoPlanRepository`.
- STORY-054 — `MongoSubscriptionRepository` and `MongoInvoiceRepository`.
