# Subscriptions and invoices

## Overview

Stores which organization subscribed to which plan, and the invoices for it, as the payment provider reports them.
Implements the `Subscription` and `Invoice` entities of plan §4.8 and §6, on PostgreSQL and MongoDB. It is
filled by [webhooks](billing-checkout.md). Organizations see what is stored through
[`GET /api/billing/subscriptions`](billing-checkout.md#the-list-of-subscriptions), and
[quota enforcement](quota-enforcement.md) looks up the plan of an organization here.

## Interfaces / contracts

- `Subscription` (`app/domain/billing/subscriptions.py`) — `id`, `org_id`, `plan_id`, `provider`,
  `provider_subscription_id`, `status` (`SubscriptionStatus`), `current_period_end` (may be `None`) and `reported_at`.
- `Invoice` (same module) — `id`, `subscription_id`, `provider_invoice_id`, `amount` (smallest unit of the currency,
  negative for a credit), `currency`, `status` (`InvoiceStatus`), `issued_at` and `reported_at`.
- `ISubscriptionRepository` (`app/domain/billing/repository.py`), from
  `RepositoryFactory.get_subscription_repository(backend=None)`:
  - `save(subscription) -> Subscription` — creates or updates, see below. `SubscriptionOwnerError` if the provider's
    subscription is stored for another organization.
  - `get(org_id, subscription_id)` — or `None`.
  - `get_by_provider_id(provider, provider_subscription_id)` — or `None`. See [Organizations](#organizations).
  - `list_by_org(org_id)` — all of them, also those that are over, last reported first.
  - `delete(org_id, subscription_id)` — with its invoices. `SubscriptionNotFoundError` if there is none.
- `IInvoiceRepository` (same module), from `RepositoryFactory.get_invoice_repository(backend=None)`:
  - `save(org_id, invoice) -> Invoice` — creates or updates. `SubscriptionNotFoundError` if the organization doesn't have
    the subscription.
  - `get(org_id, invoice_id)` — or `None`.
  - `list_by_subscription(org_id, subscription_id)` — last issued first.
  - `delete(org_id, invoice_id)` — `InvoiceNotFoundError` if there is none.
- `PostgresSubscriptionRepository` and `PostgresInvoiceRepository` (tables `subscriptions` and `invoices`, migration
  `0009`), `MongoSubscriptionRepository` and `MongoInvoiceRepository` (collection `subscriptions`).

`reported_at` and `currency` aren't in the plan. The first is needed to recognize outdated reports, and without the
second an amount has no meaning.

### Saving reports

Webhooks can come twice, at the same moment and in the wrong order. `save` is one atomic step that allows for that:

- **One record** per `provider` and `provider_subscription_id`, and per subscription and `provider_invoice_id`. A unique
  index ensures it for subscriptions in both databases, and for invoices in Postgres. In MongoDB, the invoices are in the
  record of their subscription, and the update itself ensures it.
- **The newest state stays:** a report with an earlier `reported_at` than the stored one changes nothing. `save` returns
  what is stored, so compare it with what was given to see whether it was applied.
- **The ids never change:** `id` stays the one of the first save, and a subscription never moves to another organization.
- **Reports with the same `reported_at`:** the one with the more advanced status stays, as Stripe's times only have full
  seconds. So `pending` replaces nothing else, nothing replaces `canceled`, and an invoice goes from `draft` over `open`
  and `uncollectible` to `paid` or `void` (`replaceable_statuses`). If neither is more advanced, the one saved last stays.

What it leaves to the caller:

- **`reported_at` must be the provider's time** (`WebhookEvent.occurred_at`). With the local clock, later webhooks could
  seem outdated. The result of `cancel_subscription` has no time, so leave storing it to the webhook that follows.
- **An invoice that comes before its subscription** can't be stored. The webhook has to fail, so that it's sent again.
- **Event ids** are remembered by [`IWebhookEventRepository`](billing-checkout.md#how-webhooks-are-applied-once).
- **Several subscriptions** of one organization are allowed, also several active ones: refusing to store what a customer
  pays for would be worse. Prevent a second one at checkout, and choose by `status` when reading the list.

### Organizations

Every method takes or checks the `org_id`, and another organization's record looks like a missing one. An invoice belongs
to the organization of its subscription. The one exception is `get_by_provider_id`, because a webhook about an invoice
doesn't say whose it is. It is only for verified reports of the provider, never for what a user asks for.

### Differences between the databases

- Postgres refuses a subscription to a plan that isn't stored (`IntegrityError`), so [seed the
  plans](billing-plans.md#seeding). MongoDB doesn't check.
- MongoDB keeps times in milliseconds, and limits a subscription with its invoices to 16 MB, tens of thousands of invoices.
- Switching `db.active` copies nothing, so subscriptions and invoices have to be moved by other means first.

## Config knobs

None added. `system_config.db.active` decides which database is used. See
[docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

From `backend/`; all but the last need Docker:

- `pytest tests/contract/test_subscription_repository.py tests/contract/test_invoice_repository.py -q` — both contracts on
  a real Postgres and MongoDB: all operations, repeated, outdated and simultaneous reports, and access by another
  organization.
- `pytest tests/integration/db/postgres/test_subscription_migration.py -q` — the migration matches the models and can be
  reverted.
- `pytest tests/unit/core/test_repository_factory.py -q` — registration.

## Story references

- STORY-054 — everything above, except:
- STORY-055 — which of several reports with the same time stays.
