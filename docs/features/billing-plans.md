# Billing plans

## Overview

The plans a customer can choose from, with their price and quotas, stored in the database and readable by anybody
through `GET /api/plans`. Implements the `Plan` entity of plan §4.8 and §6 and its route in §7. [Quota
enforcement](quota-enforcement.md) applies the quotas. Buying one is described in [checkout](billing-checkout.md).

## Interfaces / contracts

- `Plan` (`app/domain/billing/entities.py`) — `id`, `name`, `price_cents` (smallest unit of the currency), `currency`
  (ISO 4217, upper case), `interval` (`PlanInterval`: `month` or `year`) and `quotas_json`, such as
  `{"max_docs": 500, "max_tokens_per_month": 2000000, "max_seats": 5}`. Plans belong to no organization.
- `IPlanRepository` (`app/domain/billing/repository.py`) — from `RepositoryFactory.get_plan_repository(backend=None)`,
  by default for the active database:
  - `list_all()` — every plan by price, then by id.
  - `get(plan_id)` — or `None`.
  - `add_if_missing(plan)` — stores the plan and returns `True`, or returns `False` if its id exists. An existing plan
    is never changed, also if several processes do this at once.
- `PostgresPlanRepository` (table `plans`, migration `0008`) and `MongoPlanRepository` (collection `plans`).
- `GET /api/plans` (`app/api/plans.py`) — no authentication. Returns a list of objects with the fields of `Plan`, and an
  empty list if no plans are stored.

### Seeding

The migration only creates the table. The default plans are stored by a command, run from `backend/`:

```
python -m app.maintenance.seed_plans                   # the active database
python -m app.maintenance.seed_plans --backend mongo   # a certain one
```

- Run it after the migrations, and for the other database **before** switching `db.active`: switching copies no data, so
  without it `GET /api/plans` returns an empty list, and no quotas are enforced.
- It can be repeated, and never changes a stored plan. A default plan that was deleted is added again.
- The ids are fixed, so a plan has the same id in both databases.

The plans are in `app/domain/billing/default_plans.py`. **Names, prices and quotas are placeholders:**

| Plan | Price per month | `max_docs` | `max_tokens_per_month` | `max_seats` |
|---|---|---|---|---|
| Free | 0 USD | 10 | 100,000 | 1 |
| Pro | 29 USD | 500 | 2,000,000 | 5 |
| Enterprise | 299 USD | 10,000 | 50,000,000 | 100 |

Changing that file only affects databases seeded later. There is no endpoint to change a stored plan, so that takes an
update in the database. In MongoDB, `quotas_json` is a string with JSON.

## Config knobs

None added. `system_config.db.active` decides which database is read. See
[docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

From `backend/`; all but the last need Docker:

- `pytest tests/contract/test_plan_repository.py -q` — the repository and the seeding on Postgres and MongoDB.
- `pytest tests/integration/billing -q` — runs the command, then requests `GET /api/plans` without a token on Postgres,
  on MongoDB after a switch, and back.
- `pytest tests/integration/db/postgres/test_plan_migration.py -q` — the migration matches the model and can be reverted.
- `pytest tests/unit/core/test_repository_factory.py -q` — registration.

## Story references

- STORY-052 — everything above, except:
- STORY-055 — `IPlanRepository.get`.
