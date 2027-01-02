# Checkout, subscriptions, webhooks and cancellation

## Overview

The endpoints with which an organization buys a plan, sees what it bought and cancels it, and the one that takes the
payment provider's reports. Implements the `/api/billing/*` routes of plan §7 and the webhook handling of §4.8. Connects the
[payment providers](payment-providers.md) with the [stored subscriptions and invoices](subscriptions-and-invoices.md).
The plan's [quotas](quota-enforcement.md) apply as soon as the webhook is stored. Its pages are in the
[billing UI](billing-ui.md).

## Interfaces / contracts

### Endpoints (`app/api/billing.py`)

- `POST /api/billing/checkout-session` — body `{"plan_id"}`. Returns `{"id", "url"}`; send the browser to `url`. Nothing
  is sold by this, nor by the customer coming back: the subscription appears with the webhook. Refused with 404 (no such
  plan), 400 (free plan), 409 (there is a running subscription) or 503 (the provider fails).
- `GET /api/billing/subscriptions` — all subscriptions of the organization with their invoices, `[]` if there are none.
  See [below](#the-list-of-subscriptions).
- `POST /api/billing/cancel` — optional body `{"subscription_id"}`, needed only if several are running. Stops the renewal
  and returns `{"subscription_id", "status", "current_period_end", "cancel_at_period_end"}`. The status normally stays
  `active` until the period ends. Refused with 404 (no such running subscription), 409 (several: the message has their
  ids) or 503.
- `POST /api/billing/webhook/{provider}` — for the provider, e.g. `/api/billing/webhook/stripe`. Returns 204 if the event
  is stored, was stored before or doesn't matter here. Anything else makes the provider send it again: 400 (not signed
  by it), 404 (unknown provider), 413 (over 1 MiB), 503 (can't be stored yet) or 500.

**Who may buy, cancel and see subscriptions:** owners and administrators of the organization; other members get a 403.
A user without an organization is alone in their scope, so they may, whatever their role. Only subscriptions of the user's own organization
are ever looked at, and another one's id gets the same 404 as one that doesn't exist.

### The list of subscriptions

```json
[
  {
    "id": "5f0c6c1e-3f0b-4a53-9d0e-6a1f2b7c8d90",
    "plan": {"id": "0b9d8a52-7c41-4a0e-8f63-2d5e1c9b7a34", "name": "Team"},
    "provider": "stripe",
    "status": "active",
    "current_period_end": "2027-02-01T09:30:00Z",
    "invoices": [
      {
        "id": "c2a7e4d8-91b6-4f35-b0c8-7e3d5a6f1b20",
        "amount": 1999,
        "currency": "EUR",
        "status": "paid",
        "issued_at": "2027-01-02T09:30:00Z"
      }
    ]
  }
]
```

- **Order:** the subscription reported last comes first, which isn't always a running one. Invoices: last issued first.
- **Subscriptions that are over** are included, and several can be running, so choose by `status`.
- `status` is `pending`, `trialing`, `active`, `past_due`, `suspended` or `canceled`; that of an invoice `draft`, `open`,
  `paid`, `uncollectible` or `void`.
- `amount` is in the smallest unit of the currency, and negative for a credit.
- `current_period_end` is `null` if the provider gives no date, and `plan.name` if the plan is no longer stored.
- It shows what webhooks reported and never asks the provider. So a new subscription can be missing for a moment after the
  customer comes back from the payment page.

### Classes

- `BillingService` (`app/domain/billing/service.py`) — `start_checkout`, `list_subscriptions`, `cancel` and
  `handle_webhook`, for any provider and database. `list_subscriptions` returns `SubscriptionOverview`s: a `Subscription`,
  the name of its plan and its `Invoice`s.
- `IWebhookEventRepository` (`app/domain/billing/repository.py`) — `is_processed(provider, event_id)` and
  `mark_processed(provider, event_id)`, from `RepositoryFactory.get_webhook_event_repository(backend=None)`. Implemented
  by `PostgresWebhookEventRepository` (table `webhook_events`, migration `0010`) and `MongoWebhookEventRepository`
  (collection `webhook_events`).

### How webhooks are applied once

1. The provider verifies the signature over the raw body. Before that, nothing in it is used.
2. An event whose id is remembered is acknowledged and ignored.
3. The state is stored, and **only then** the id. An event that fails midway is therefore applied when it is sent again.

Simultaneous deliveries of one event can both reach step 3. That is harmless, because `save` is atomic and keyed by the
provider's id: both store the same state in the same record. `save` also keeps the newest state if events come in the
wrong order, and the more advanced one if they have the same second.

- **An invoice before its subscription** gets a 503 and is stored when the provider sends it again. This can be normal
  for a new subscription, as Stripe sends both at nearly the same time.
- **An unknown plan** gets a 503 too, and an error in the log: somebody pays for it. Add the plan, e.g. by
  [seeding](billing-plans.md#seeding).
- **Subscriptions without our `org_id` and `plan_id`** are ignored, unless they are already stored.

### Limits

- **Two payment pages** opened before either is paid can both be paid. The check for a running subscription only sees
  what webhooks reported. Stripe has a setting that limits customers to one subscription.
- **Changing the plan** isn't possible, only cancelling and buying again after the end of the period.
- **That a subscription was cancelled** isn't stored, only returned by the cancel request, until the provider reports its
  end. Until then, the list shows it like one that will be renewed.
- **The list has no pages**, and reads the invoices of each subscription with a query of its own.
- **Use a Stripe account of its own.** Invoices for subscriptions of other software can't be told from those that came
  too early, so they get a 503 each time, and Stripe disables endpoints that keep failing.
- **Event ids are kept forever.** Those older than the provider's retries can be deleted by `processed_at`.

### Setting up Razorpay and PayPal

- **Razorpay:** create a webhook for `https://<backend>/api/billing/webhook/razorpay` with all `subscription.*` events, and
  put the secret entered there in `RAZORPAY_WEBHOOK_SECRET`. Subscriptions must be enabled for the account.
- **PayPal:** create a webhook for `https://<backend>/api/billing/webhook/paypal` with `BILLING.SUBSCRIPTION.*` and
  `PAYMENT.SALE.COMPLETED`, and put its id in `PAYPAL_WEBHOOK_ID`.

They don't do everything like Stripe: see the
[differences](payment-providers.md#differences-between-the-providers).

### Setting up Stripe

Create a webhook endpoint for `https://<backend>/api/billing/webhook/stripe` that sends `customer.subscription.*` and
`invoice.*`, and put its signing secret in `STRIPE_WEBHOOK_SECRET`.

## Config knobs

- `BILLING_RETURN_URL` — the frontend page to which the customer returns, with `checkout=success` or `checkout=canceled`
  added to its query. Only set by the operator, so that no request can choose where customers are sent.
- `system_config.payment.active` — the provider for new sales. Webhooks and cancellations use the one that sold the
  subscription.
- `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` — see [payment providers](payment-providers.md#config-knobs).

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

From `backend/`, with Docker:

- `pytest tests/integration/billing/test_billing.py -q` — real requests on both databases, with the real `stripe` SDK over
  a mocked HTTP transport and webhooks signed locally: tampered, duplicate, simultaneous, failed and out-of-order
  deliveries, checkout, the list of subscriptions, cancellation, and who may do what.
- `pytest tests/contract/test_webhook_event_repository.py -q` — the contract on a real Postgres and MongoDB.
- `pytest tests/integration/db/postgres/test_webhook_event_migration.py -q` — the migration.

Nothing was tried against Stripe itself, also not in its test mode.

## Story references

- STORY-055 — everything above, except:
- STORY-055A — the list of subscriptions.
- STORY-057 — setting up Razorpay and PayPal.
