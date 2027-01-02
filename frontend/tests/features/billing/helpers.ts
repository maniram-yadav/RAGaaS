import type { Plan, Subscription } from "../../../features/billing/types";

export const plan = (fields: Partial<Plan> = {}): Plan => ({
  id: "11111111-0000-4000-8000-000000000001",
  name: "Pro",
  price_cents: 2_900,
  currency: "USD",
  interval: "month",
  quotas_json: { max_docs: 500, max_tokens_per_month: 2_000_000, max_seats: 5 },
  ...fields,
});

export const subscription = (fields: Partial<Subscription> = {}): Subscription => ({
  id: "22222222-0000-4000-8000-000000000001",
  plan: { id: plan().id, name: "Pro" },
  provider: "stripe",
  status: "active",
  current_period_end: "2027-02-10T12:00:00Z",
  invoices: [],
  ...fields,
});
