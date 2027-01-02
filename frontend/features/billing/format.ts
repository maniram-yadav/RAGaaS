import type { InvoiceStatus, Plan, SubscriptionStatus } from "./types";

/** `amount` is in the smallest unit of the currency, which isn't always a hundredth: 500 JPY is ¥500. */
export function formatMoney(amount: number, currency: string): string {
  const format = new Intl.NumberFormat("en-US", { style: "currency", currency });
  return format.format(amount / 10 ** (format.resolvedOptions().maximumFractionDigits ?? 2));
}

export function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString("en-US", { dateStyle: "long" });
}

const limit = (value: number | undefined) => value?.toLocaleString("en-US") ?? "Unlimited";

/**
 * The quotas that the backend enforces. `max_seats` isn't one of them, and nothing
 * adds members to an organization yet, so it isn't advertised.
 */
export function planLimits({ quotas_json: quotas }: Plan): string[] {
  return [
    `${limit(quotas.max_docs)} documents`,
    `${limit(quotas.max_tokens_per_month)} chat tokens per month`,
  ];
}

export const SUBSCRIPTION_STATUS: Record<SubscriptionStatus, string> = {
  pending: "Waiting for payment",
  trialing: "Trial",
  active: "Active",
  past_due: "Payment overdue",
  suspended: "Suspended",
  canceled: "Ended",
};

export const INVOICE_STATUS: Record<InvoiceStatus, string> = {
  draft: "Draft",
  open: "Open",
  paid: "Paid",
  uncollectible: "Not collected",
  void: "Void",
};
