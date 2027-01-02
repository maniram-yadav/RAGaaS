import { useState } from "react";

import { Button } from "../../../components/ui/Button";
import { Card } from "../../../components/ui/Card";
import { Table } from "../../../components/ui/Table";
import { INVOICE_STATUS, SUBSCRIPTION_STATUS, formatDate, formatMoney } from "../format";
import { isRunning } from "../rules";
import type { Cancellation, Invoice, Subscription, SubscriptionStatus } from "../types";
import { CancelDialog } from "./CancelDialog";

/** What the status means for the customer, where its name doesn't say it. */
const EXPLANATIONS: Partial<Record<SubscriptionStatus, string>> = {
  pending: "The plan starts once the payment is confirmed.",
  past_due: "The last payment failed. You can still use the plan while it is tried again.",
  suspended: "The plan doesn't apply at the moment, usually because a payment is missing.",
};

interface SubscriptionCardProps {
  subscription: Subscription;
  onCanceled?: () => void;
}

export function SubscriptionCard({ subscription, onCanceled }: SubscriptionCardProps) {
  const [dialogOpen, setDialogOpen] = useState(false);
  const [cancellation, setCancellation] = useState<Cancellation | null>(null);

  // The list still has the state from before the cancellation.
  const { status, current_period_end: periodEnd } = cancellation ?? subscription;
  const planName = subscription.plan.name ?? "Plan no longer offered";

  return (
    <Card title={planName} role="group" aria-label={`Subscription: ${planName}`}>
      <div className="space-y-4">
        <div className="space-y-1 text-sm text-neutral-600">
          <p className="font-medium text-foreground">
            Status: {SUBSCRIPTION_STATUS[status] ?? status}
          </p>
          {EXPLANATIONS[status] ? <p>{EXPLANATIONS[status]}</p> : null}
          {!cancellation && isRunning(subscription) ? (
            <p>
              {periodEnd ? `The current period ends on ${formatDate(periodEnd)}. ` : ""}
              If you canceled the subscription, that is only shown here once it has ended.
            </p>
          ) : null}
          {cancellation ? <p role="status">{cancellationText(cancellation)}</p> : null}
        </div>

        <div>
          <h4 className="text-sm font-medium text-foreground">Invoices and payments</h4>
          <Table<Invoice>
            columns={[
              { key: "issued_at", header: "Date", render: (row) => formatDate(row.issued_at) },
              {
                key: "amount",
                header: "Amount",
                render: (row) => formatMoney(row.amount, row.currency),
              },
              {
                key: "status",
                header: "Status",
                render: (row) => INVOICE_STATUS[row.status] ?? row.status,
              },
            ]}
            rows={subscription.invoices}
            emptyState="None yet. They can appear some time after the payment."
          />
        </div>

        {!cancellation && isRunning(subscription) ? (
          <Button variant="secondary" size="sm" onClick={() => setDialogOpen(true)}>
            Cancel subscription
          </Button>
        ) : null}
      </div>
      {dialogOpen ? (
        <CancelDialog
          subscription={subscription}
          planName={planName}
          onClose={() => setDialogOpen(false)}
          onCanceled={(result) => {
            setCancellation(result);
            setDialogOpen(false);
            onCanceled?.();
          }}
        />
      ) : null}
    </Card>
  );
}

function cancellationText({ status, current_period_end, cancel_at_period_end }: Cancellation) {
  if (status === "canceled") return "You canceled this subscription, and it has ended.";
  if (!cancel_at_period_end) return "The payment provider has accepted the cancellation.";
  return current_period_end
    ? `You canceled this subscription. It won't be renewed, and ends on ${formatDate(current_period_end)}.`
    : "You canceled this subscription. It won't be renewed.";
}
