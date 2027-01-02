import type { AuthUser } from "../auth/types";
import type { Plan, Subscription, SubscriptionStatus } from "./types";

/** The backend's `get_billing_user`: a user without an organization decides for themselves. */
export function canManageBilling(user: Pick<AuthUser, "role" | "org_id">): boolean {
  return !user.org_id || user.role === "owner" || user.role === "admin";
}

export const NOT_ALLOWED = "Only an owner or administrator of your organization can manage its billing.";

// The backend's `_RUNNING`. It sells no second subscription next to one of these, and only these can be canceled.
const RUNNING: readonly SubscriptionStatus[] = ["trialing", "active", "past_due", "suspended"];

export function isRunning({ status }: Pick<Subscription, "status">): boolean {
  return RUNNING.includes(status);
}

/** Only amounts above 0 can be bought. The free plan applies to everybody without a subscription. */
export function isFree(plan: Plan): boolean {
  return plan.price_cents <= 0;
}
