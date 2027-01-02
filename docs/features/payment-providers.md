# Payment providers

## Overview

One interface for selling subscriptions, whatever the payment provider, implemented for Stripe, Razorpay and PayPal.
Implements `IPaymentProvider` of plan §4.8. Used by the [endpoints](billing-checkout.md) for checkout, webhooks and
cancellation, and what it reports is stored by [these repositories](subscriptions-and-invoices.md).

## Interfaces / contracts

- `IPaymentProvider` (`app/domain/billing/payments.py`):
  - `create_checkout_session(*, plan, org_id, success_url, cancel_url) -> CheckoutSession` — `id` and `url` of the page
    where the customer pays. Nothing is sold until a webhook reports the subscription.
  - `handle_webhook(payload, headers) -> WebhookEvent` — verifies the request and translates it. Changes nothing.
    `payload` must be the raw body.
  - `cancel_subscription(provider_subscription_id) -> ProviderSubscription` — stops the renewal. The customer keeps the
    paid period. The subscription normally stays `active` with `cancel_at_period_end`, and becomes `canceled` by a
    later webhook. **Not with PayPal**, where it ends at once (see below).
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
- **Logs:** at `DEBUG`, the SDK logs the bodies of requests and answers, which have customer data. At `INFO`, it logs
  Stripe's own error messages.
- **Webhooks** are refused if the signature is wrong or older than 5 minutes. The endpoint created at Stripe must send
  `customer.subscription.*` and `invoice.*`. Its API version can be the SDK's (2024-06-20) or a newer one: fields moved
  by 2025-03-31 are found in both places.

### Differences between the providers

| | Stripe | Razorpay | PayPal |
|---|---|---|---|
| The customer is sent back after paying | yes | **no** | yes |
| A cancelled subscription lasts until the paid period ends | yes | yes | **no, it ends at once** |
| Renewed until it is cancelled | yes | for 10 years | yes |
| What is stored as an invoice | invoice | invoice | each payment |
| The webhook is verified | here | here | by a request to PayPal |

### Razorpay

`RazorpayProvider` (`app/infrastructure/payment/razorpay_provider.py`), through the REST API:

- **No way back:** the page for subscriptions takes no return URL, so `success_url` and `cancel_url` are unused and the
  customer stays at Razorpay. Only Razorpay's JavaScript checkout on a page of our own could change that.
- **Checkout** creates a plan and a subscription at Razorpay each time. The page can be used for 24 hours.
- **Duration:** Razorpay needs a number of payments, which is 120 months or 10 years. It reports `completed`, which is
  `canceled` here, with the last payment, so the last paid period is lost.
- **Status:** `created` and `authenticated` are `pending`, `pending` is `past_due`, `halted` and `paused` are `suspended`,
  `completed` and `expired` are `canceled`.
- **Cancelling** waits for the end of the period only if the subscription is active. Otherwise it ends at once. That a
  cancellation is scheduled is only in the answer to it, not in webhooks: Razorpay's objects don't show it.
- **Event ids** are in the header `x-razorpay-event-id`, which isn't signed. An old request repeated with another id is
  processed again, but its time is signed, so it can't replace a newer state.
- **Invoices** come from the payment in `subscription.charged`, or from `invoice.*` events.

### PayPal

`PayPalProvider` (`app/infrastructure/payment/paypal_provider.py`), through the REST API:

- **Cancelling ends the subscription at once,** also if a month or year is paid. Its [quotas](quota-enforcement.md) then
  fall back to the free plan, and nothing is refunded. PayPal's Subscriptions API has no cancellation for the end of
  the period. Decide how to handle this before selling through PayPal.
- **Checkout** creates a product, a plan and a subscription at PayPal each time.
- **Our ids** are in `custom_id`, as `<plan id>:<org id>`.
- **Status:** `APPROVAL_PENDING` and `APPROVED` are `pending`, `EXPIRED` is `canceled`. An `ACTIVE` one with failed payments
  is `past_due`, or `pending` if nothing was ever paid. After 3 failed payments PayPal suspends it.
- **Webhooks** are verified by PayPal (`verify-webhook-signature`), and then the subscription is requested, because a
  renewal only has an event about the payment. So each one needs up to three requests, and gets a 503 if PayPal can't be
  reached. Forged ones that have all headers also cause a request.
- **Invoices:** PayPal makes none for subscriptions. Each payment is reported as one, without a page. Refunds don't change
  it, and a failed payment makes none. `get_invoice` uses `/v1/payments/sale`, which PayPal calls deprecated.

### Requests of Razorpay and PayPal

`HttpApi` (`app/infrastructure/payment/http_api.py`) sends them: 15 seconds per attempt, up to 3 attempts for network
errors and the statuses 429 and 5xx, and errors without the vendor's text.

### Adding a provider

One new module in `app/infrastructure/payment/` that calls `register_payment_provider("<name>")`, and its entry in
`_PAYMENT_PROVIDER_MODULES`. The admin config API then accepts the name. Its secrets are new fields of `Settings`. For the
contract tests, add a fake of its API to `tests/contract/payment_backends.py`.

## Config knobs

- `system_config.payment.active` (fallback `PAYMENT_ACTIVE`) — the provider for new sales: `stripe`, `razorpay` or `paypal`.
- `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET`
- `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET`
- `PAYPAL_CLIENT_ID`, `PAYPAL_CLIENT_SECRET`, `PAYPAL_WEBHOOK_ID`, and `PAYPAL_SANDBOX` for the test environment

Only read from the environment. All but the last are required to use the provider.

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

From `backend/`, without Docker:

- `pytest tests/contract/test_payment_provider.py -q` — the same contract for all providers, each over a fake of its API
  that keeps state: buying, payments, renewals, cancelling, forged and repeated webhooks, retries and errors.
- `pytest tests/unit/infrastructure/payment -q` — what is particular to each: every status, the requests, and for Stripe
  expired webhooks and events of both API versions.
- `pytest tests/unit/core/test_payment_provider_factory.py tests/unit/core/test_config_schema.py -q` — choosing the
  provider, and what the admin config API accepts.

With Docker: `pytest tests/integration/billing/test_other_providers.py -q` — buying, repeated and unordered webhooks, and
cancelling through the endpoints, for all providers on Postgres and MongoDB.

Nothing was tried against the providers themselves, also not in their test modes. The fakes follow their documentation.

## Story references

- STORY-053 — the interface, the factory and Stripe.
- STORY-057 — Razorpay, PayPal and the contract tests.
