# Payment providers

## Overview

One interface for selling subscriptions, whatever the payment provider, with Stripe as the first implementation.
Implements `IPaymentProvider` of plan §4.8. Nothing calls it yet: the endpoints for checkout, webhooks and cancellation
are STORY-055, and what they report is stored by
[these repositories](subscriptions-and-invoices.md).

## Interfaces / contracts

- `IPaymentProvider` (`app/domain/billing/payments.py`):
  - `create_checkout_session(*, plan, org_id, success_url, cancel_url) -> CheckoutSession` — `id` and `url` of the page
    where the customer pays. Nothing is sold until a webhook reports the subscription.
  - `handle_webhook(payload, headers) -> WebhookEvent` — verifies the request and translates it. Changes nothing.
    `payload` must be the raw body.
  - `cancel_subscription(provider_subscription_id) -> ProviderSubscription` — stops the renewal. The customer keeps the
    paid period. With Stripe, the subscription stays `active` with `cancel_at_period_end`, and becomes `canceled` by a
    later webhook.
  - `get_invoice(provider_invoice_id) -> ProviderInvoice`
- `WebhookEvent` — `id`, `type` (for logs), `occurred_at`, and the new state as `subscription` or `invoice`. Both are
  `None` for an event about anything else, which can be acknowledged and ignored.
- `ProviderSubscription` — `id`, `status` (`SubscriptionStatus`), `current_period_end`, `cancel_at_period_end`, and the
  `org_id` and `plan_id` given at checkout, or `None` if it was sold by other means.
- `ProviderInvoice` — `id`, `subscription_id`, `amount_cents`, `currency`, `status` (`InvoiceStatus`), `issued_at`, `url`.
- `PaymentProviderError` — missing credentials, a failed request, or an answer that can't be understood. Its subclass
  `WebhookVerificationError` means that a webhook isn't proven to be the provider's. The messages have no credentials,
  customer data or text of the vendor.
- `PaymentProviderFactory` (`app/core/payment_provider_factory.py`) — `get()` returns the active provider, and
  `get("stripe")` a certain one. Webhooks and cancellations need the provider that sold the subscription, which may no
  longer be the active one. An unknown name is a `ValueError`.

### What the caller of `handle_webhook` has to do

- **Duplicates:** an event delivered twice is returned twice, with the same `id`. Remember the ids.
- **Order:** isn't guaranteed. `occurred_at` tells which event is newer, but Stripe's only has full seconds.
- **Other sales:** a subscription without `org_id` wasn't sold by this application.

### Stripe

`StripeProvider` (`app/infrastructure/payment/stripe_provider.py`), through the `stripe` SDK:

- **Prices** are sent with each checkout, so plans needn't be created at Stripe. In return, Stripe makes a new product
  for every checkout.
- **Status:** `incomplete` is `pending`, `incomplete_expired` is `canceled`, `unpaid` and `paused` are `suspended`. The
  others keep their name.
- **Requests** time out after 15 seconds and are tried up to 3 times with the same idempotency key.
- **Logs:** at `DEBUG`, the SDK logs the bodies of requests and answers, which have customer data, but never the secrets.
- **Webhooks** are refused if the signature is wrong or older than 5 minutes. The endpoint created at Stripe must send
  `customer.subscription.*` and `invoice.*`. Its API version can be the SDK's (2024-06-20) or a newer one: fields moved
  by 2025-03-31 are found in both places.

### Adding a provider

One new module in `app/infrastructure/payment/` that calls `register_payment_provider("<name>")`, and its entry in
`_PAYMENT_PROVIDER_MODULES`. The admin config API then accepts the name. Its secrets are new fields of `Settings`.

## Config knobs

No new keys.

- `system_config.payment.active` (fallback `PAYMENT_ACTIVE`) — the provider for new sales. Only `stripe` exists.
- `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` — both required, and only read from the environment.

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

From `backend/`, without Docker:

- `pytest tests/unit/infrastructure/payment -q` — every method through the real SDK over a mocked HTTP transport: requests
  and answers, retries, errors without secrets, tampered and expired webhooks, and events of both API versions.
- `pytest tests/unit/core/test_payment_provider_factory.py tests/unit/core/test_config_schema.py -q` — choosing the
  provider, and what the admin config API accepts.

Nothing was tried against Stripe itself, also not in its test mode.

## Story references

- STORY-053 — everything above.
