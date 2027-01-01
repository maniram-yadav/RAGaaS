# Admin config API

## Overview

`GET` and `PUT /api/admin/config` let an administrator read and change `system_config` at runtime: the active database,
storage and providers, and their tunables. Writes are validated first and recorded in an audit log. Implements plan §7
(API), §11 (audit log of admin config changes) and the "validation on config write" mitigation of §15. When a change
reaches the running processes is described in [Config service](config-service.md#runtime-switching).

## Interfaces / contracts

Only `Role.ADMIN` has access: others get a 403, requests without a valid token a 401. An organization's `OWNER` isn't
enough, because `system_config` applies to every organization.

### `GET /api/admin/config`

Returns every section, such as `{"db": {"active": "postgres"}, "retrieval": {"top_k": 5}, ...}`. Settings missing in
MongoDB have the default of the server's environment. Settings the application doesn't know, and values that look like a
credential, are left out.

### `PUT /api/admin/config`

The body has the same shape, but only needs the settings to change:

```json
{"storage": {"active": "s3", "s3": {"bucket": "files", "region": "eu-west-1"}}}
```

- **Partial writes:** the body is a JSON merge patch (RFC 7396). What it doesn't mention keeps its value, lists are
  replaced, and `null` removes a setting, which only works for optional ones (`ingestion.chunking.by_file_type.*`).
- **What is stored:** always the complete section, without unknown settings. From then on, the environment defaults of
  that section no longer apply.
- **Unchanged sections** are neither validated nor written, so the response of `GET` can be edited and sent back.
- **200:** `{"config": <like GET>, "warnings": [...]}`. The warnings say what a switch doesn't do, such as moving data.
- **422:** nothing was saved. `detail` is a list of `{"type", "loc", "msg"}` like FastAPI's own errors, with one entry
  per problem. It never repeats a refused value.
- **503:** a section could not be audited or stored. `detail` names it and the sections saved before it: each section is
  saved on its own, `db` last.

### Validation

`app.core.config_schema` has one model per section, in `SECTION_SCHEMAS`. All settings are required, types are strict, and
unknown settings are refused.

- **Providers** must be in the registry of their factory, so a new one is accepted without a change here. A database
  backend must have every repository (`available_backends()` in `repository_factory.py`).
- **Newly selected or reconfigured providers** are also built once, without a request to them. That finds a missing
  bucket, and a missing credential in the environment of the API process. It doesn't prove that they work.
- **`payment.active`** only accepts `stripe`, the only payment provider so far (STORY-053).
- **Credentials:** there is no setting for one, and free texts that look like one (`sk-...`, `AKIA...`,
  a URL with a password, ...) are refused. That is a last resort: many credentials have no recognizable shape.

### Audit log

- `IAdminAuditLogRepository` (`app/domain/admin/repository.py`) has only `add`. Implementations:
  `PostgresAdminAuditLogRepository` (table `admin_audit_logs`, migration `0007`) and `MongoAdminAuditLogRepository`
  (collection `admin_audit_logs`), from `RepositoryFactory.get_admin_audit_log_repository(backend=None)`.
- `AdminAuditLog` is who (`actor_id`, `actor_email`), what (`action`, `target`, which is the section, and `changes` with
  the old and new value of each setting), and when (`created_at`, by the database's clock). There is one entry per changed
  section. Refused requests aren't recorded.
- **Order:** the entry is stored before the change. If that fails, nothing changes. If the change fails afterwards, a
  second entry `config.update_failed` follows.
- **Switching `db.active`** is recorded in the old and the new database. If the new one is unreachable or not migrated,
  the switch is refused, as nobody could log in to undo it.

`AdminConfigService` (`app/domain/admin/config_service.py`) does all this, through `ConfigService` and the interface above.

### Limits

- No endpoint makes somebody an administrator: signup always creates a `member`. Set `role` to `admin` in the database.
- After switching `db.active`, administrators need an account with that role in the new database. Without one, only
  editing `system_config` in MongoDB gets back.
- Two administrators changing the same section at the same moment: the last write wins.
- The audit log has no endpoint, and isn't protected against somebody with access to the database.
- `storage.local.base_path` accepts any path, so an administrator can choose any directory the server may write to.

## Config knobs

None added. The API changes all sections of `system_config`. `config_cache_ttl_seconds` isn't one of them: it is only
read from the environment. See [docs/reference/configuration.md](../reference/configuration.md).

## Testing

From `backend/`; the last two need Docker:

- `pytest tests/unit/core/test_config_schema.py tests/unit/domain/admin -q` — validation of every section, credentials,
  partial writes, and failures of the audit log or of MongoDB.
- `pytest tests/contract/test_admin_audit_log_repository.py -q` — the audit log on Postgres and MongoDB.
- `pytest tests/integration/admin tests/integration/db/postgres/test_admin_audit_log_migration.py -q` — real requests over
  Postgres, MongoDB and Redis: access by role, valid and invalid writes, switching the database and back, an unreachable
  new database, and a failing audit log.

## Story references

- STORY-050 — everything above.
- STORY-053 — `payment.active` is checked against the registry of `PaymentProviderFactory`.
