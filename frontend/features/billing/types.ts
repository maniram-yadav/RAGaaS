/** One of the plans for sale (backend/app/api/plans.py). */
export interface Plan {
  id: string;
  name: string;
  /** In the smallest unit of the currency. */
  price_cents: number;
  currency: string;
  interval: "month" | "year";
  /** A quota that isn't named here is unlimited. */
  quotas_json: Record<string, number>;
}

export type SubscriptionStatus =
  | "pending"
  | "trialing"
  | "active"
  | "past_due"
  | "suspended"
  | "canceled";

export type InvoiceStatus = "draft" | "open" | "paid" | "uncollectible" | "void";

// A type and not an interface, because `Table` needs an index signature.
export type Invoice = {
  id: string;
  /** In the smallest unit of the currency. Negative for a credit. */
  amount: number;
  currency: string;
  status: InvoiceStatus;
  issued_at: string;
};

/** What webhooks reported about a subscription (backend/app/api/billing.py). */
export interface Subscription {
  id: string;
  /** The name is null if the plan is no longer stored. */
  plan: { id: string; name: string | null };
  provider: string;
  status: SubscriptionStatus;
  current_period_end: string | null;
  invoices: Invoice[];
}

/** The state after a cancellation. The list of subscriptions doesn't show it until a webhook arrives. */
export interface Cancellation {
  subscription_id: string;
  status: SubscriptionStatus;
  current_period_end: string | null;
  cancel_at_period_end: boolean;
}
