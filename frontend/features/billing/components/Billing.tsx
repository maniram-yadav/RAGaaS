"use client";

import Link from "next/link";
import { useEffect } from "react";

import { Button } from "../../../components/ui/Button";
import { Card } from "../../../components/ui/Card";
import { useAuth } from "../../auth/AuthProvider";
import { NOT_ALLOWED, canManageBilling, isRunning } from "../rules";
import { useSubscriptions } from "../useSubscriptions";
import { PaymentNotice } from "./PaymentNotice";
import { SubscriptionCard } from "./SubscriptionCard";

interface BillingProps {
  /** How the customer left the payment page, if that is where they come from. */
  checkout: "success" | "canceled" | null;
}

/** The backend refuses other members too; this only saves them a page that can't work. */
export function Billing({ checkout }: BillingProps) {
  const { user } = useAuth();
  if (!canManageBilling(user)) return <p role="alert">{NOT_ALLOWED}</p>;
  return <Subscriptions checkout={checkout} />;
}

function Subscriptions({ checkout }: BillingProps) {
  const { subscriptions, loadError, payment, reload, forgetPayment } = useSubscriptions(
    checkout === "success",
  );

  // Otherwise reloading or bookmarking the page would report the checkout again.
  const reported = checkout === "canceled" || payment === "confirmed";
  useEffect(() => {
    if (!reported) return;
    const url = new URL(window.location.href);
    url.searchParams.delete("checkout");
    window.history.replaceState(null, "", url);
  }, [reported]);

  const current = subscriptions?.filter(({ status }) => status !== "canceled") ?? [];
  const past = subscriptions?.filter(({ status }) => status === "canceled") ?? [];
  const running = current.filter(isRunning);

  return (
    <div className="space-y-6">
      <PaymentNotice
        payment={payment}
        canceled={checkout === "canceled"}
        running={running}
        onCheckAgain={reload}
      />

      {!subscriptions && loadError ? (
        <div role="alert" className="space-y-2 text-sm text-danger">
          <p>Your subscriptions could not be loaded. {loadError}</p>
          <Button variant="secondary" size="sm" onClick={reload}>
            Try again
          </Button>
        </div>
      ) : null}
      {!subscriptions && !loadError ? (
        <p className="text-sm text-neutral-600">Loading your subscriptions…</p>
      ) : null}

      {running.length > 1 ? (
        <p className="rounded-md border border-warning p-3 text-sm text-foreground">
          You have {running.length} running subscriptions, and each is charged on its own. Cancel
          those you don&apos;t need.
        </p>
      ) : null}
      {current.map((subscription) => (
        <SubscriptionCard
          key={subscription.id}
          subscription={subscription}
          // Its notice says that the subscription is active.
          onCanceled={forgetPayment}
        />
      ))}
      {/* Not while a payment is on its way, so that nobody buys twice. */}
      {subscriptions && running.length === 0 && payment !== "waiting" ? (
        <Card title="No paid plan">
          <p className="text-sm text-neutral-600">You have no running subscription.</p>
          <Link href="/pricing" className="mt-2 inline-block text-sm text-brand-600">
            Compare plans
          </Link>
        </Card>
      ) : null}

      {past.length > 0 ? (
        <section className="space-y-4">
          <h2 className="text-lg font-semibold text-foreground">Past subscriptions</h2>
          {past.map((subscription) => (
            <SubscriptionCard key={subscription.id} subscription={subscription} />
          ))}
        </section>
      ) : null}
    </div>
  );
}
