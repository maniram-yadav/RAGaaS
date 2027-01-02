import { apiFetch } from "../api-access/apiFetch";
import { AuthApiError } from "../auth/api";
import type { Cancellation, Subscription } from "./types";

/** A failure whose message can be shown to the user. */
export class BillingApiError extends Error {
  constructor(
    message: string,
    readonly status: number,
  ) {
    super(message);
    this.name = "BillingApiError";
  }
}

/** The text to show for anything the functions below can throw. */
export function errorMessage(error: unknown): string {
  if (error instanceof BillingApiError || error instanceof AuthApiError) return error.message;
  if (error instanceof TypeError) {
    return "We couldn't reach the server. Check your connection and try again.";
  }
  return "Something went wrong. Please try again.";
}

async function request<T>(path: `/${string}`, body?: unknown): Promise<T> {
  const response = await apiFetch(
    path,
    body === undefined
      ? undefined
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        },
  );
  if (response.ok) return response.json();
  const error = (await response.json().catch(() => null)) as { detail?: unknown } | null;
  throw new BillingApiError(
    typeof error?.detail === "string" ? error.detail : "Something went wrong. Please try again.",
    response.status,
  );
}

/** All subscriptions of the organization, also those that are over. */
export function listSubscriptions(): Promise<Subscription[]> {
  return request("/billing/subscriptions");
}

/** Resolves with the address of the payment page. Nothing is bought by this. */
export async function startCheckout(planId: string): Promise<string> {
  return (await request<{ url: string }>("/billing/checkout-session", { plan_id: planId })).url;
}

export function cancelSubscription(subscriptionId: string): Promise<Cancellation> {
  return request("/billing/cancel", { subscription_id: subscriptionId });
}
