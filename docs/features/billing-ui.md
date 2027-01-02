# Billing UI

## Overview

The pages on which a customer compares plans, buys one, and sees or cancels what they bought. Implements the plan
comparison, checkout, subscription status and invoice pages of plan §9. It is the frontend of the
[plans](billing-plans.md) and the [billing endpoints](billing-checkout.md).

## Interfaces / contracts

All in `frontend/features/billing/`:

- **`/pricing`** (`app/(marketing)/pricing/page.tsx`) — public. The server loads the plans straight from `GET /api/plans`
  (`server/plans.ts`) at each request, so `/plans` isn't on the browser's [allow-list](api-access.md). `PlanComparison` shows
  them, and `CheckoutButton` sends the browser to the payment page.
- **`/billing`** (`app/(portal)/billing/page.tsx`) — `Billing` shows the subscriptions with their invoices
  (`SubscriptionCard`), what came of a payment (`PaymentNotice`), and cancels (`CancelDialog`).
- `api.ts` — `listSubscriptions`, `startCheckout`, `cancelSubscription`, and `BillingApiError`.
- `useSubscriptions.ts` — loads the subscriptions, and waits for the webhook after a payment.
- `rules.ts` — `canManageBilling` and `isRunning`, copies of the backend's `get_billing_user` and `_RUNNING`.

`/api/backend` now forwards `GET /billing/subscriptions`, `POST /billing/checkout-session` and `POST /billing/cancel`, but
not the webhooks: providers call the backend itself.

### Behaviour worth knowing

- **Who sees what:** signed-out visitors see the plans and are asked to sign up. Members who may not manage billing get no
  buttons and no link to `/billing`. The backend checks this at every request.
- **After a payment,** the customer returns to `/billing?checkout=success`. That proves nothing, so the page asks the API
  every 3 seconds until it lists a running subscription, and only then says that it is active. After about a minute it stops,
  warns against paying again, and offers to check again. `checkout` is then removed from the address, so that a reload
  doesn't report it again.
- **Renewal is never promised.** The API doesn't tell whether a subscription was cancelled before it ends. The page shows
  the end of the current period and says so. The result of a cancellation is shown until the page is reloaded.
- **Provider differences:** the dialog says that PayPal ends a subscription at once. Razorpay doesn't send customers back, so
  they have to open "Billing" themselves. See the
  [differences](payment-providers.md#differences-between-the-providers).
- **A failed cancellation** with a 5xx or without an answer may still have reached the provider, and the dialog says so.
- **Seats aren't shown.** `max_seats` isn't enforced, and nothing adds members to an organization yet.

### Limits

- After signing up, a visitor lands on the dashboard and has to go back to the pricing page to choose a plan.
- An invoice that arrives after its subscription is only shown after a reload. Invoices have no link to a document, as the
  API has none.
- The header of `/pricing` has "Log in" also for signed-in users.
- A new quota has to be added to `planLimits` in `format.ts` to be shown.

## Config knobs

- `BILLING_RETURN_URL` (backend, existing) — must be the `/billing` page, on the origin where customers are signed in.
- `NEXT_PUBLIC_API_BASE_URL` (existing) — see [auth-ui.md](auth-ui.md).

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

- Location: `frontend/tests/features/billing/`
- Run with: `cd frontend && npm test -- tests/features/billing`
- `PricingPage.test.tsx` — the plans for every kind of visitor, checkout, and refusals, with a fake network.
- `BillingPage.test.tsx` — statuses and invoices, returning from the payment page with an early, late or missing webhook,
  and cancelling for the different providers, with a fake network.
- `format.test.ts` — amounts in currencies with and without decimals, and the limits of a plan.
- The link is covered by `tests/features/auth/session-flow.test.tsx`, the allow-list by
  `tests/features/api-access/proxy.test.ts`.
- The flow was also run in Edge against a production build and the real backend, Postgres, Redis and MongoDB: sign up, choose
  a plan, leave the payment page, pay, webhook, active subscription, refused second purchase, cancel, end. Stripe was a fake
  HTTP server that signed its webhooks locally. That script is not in the repo; the Playwright suite is STORY-062.

**Nothing was tried against Stripe itself.** The manual test in its test mode, which is the acceptance criterion of
STORY-058, is still to be done: follow [Setting up Stripe](billing-checkout.md#setting-up-stripe), choose a plan on
`/pricing`, pay with one of Stripe's test cards, and wait on `/billing` until the subscription is active.

## Story references

- STORY-058 — everything above. Builds on STORY-052 and STORY-055/055A (the endpoints) and STORY-024/024B (session and API
  access).
