import { useState } from "react";

import { Button } from "../../../components/ui/Button";
import { Modal } from "../../../components/ui/Modal";
import { BillingApiError, cancelSubscription, errorMessage } from "../api";
import { formatDate } from "../format";
import type { Cancellation, Subscription } from "../types";

interface CancelDialogProps {
  subscription: Subscription;
  planName: string;
  onClose: () => void;
  onCanceled: (result: Cancellation) => void;
}

export function CancelDialog({ subscription, planName, onClose, onCanceled }: CancelDialogProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function confirm() {
    setBusy(true);
    setError(null);
    try {
      onCanceled(await cancelSubscription(subscription.id));
    } catch (failure) {
      setError(failureText(failure));
      setBusy(false);
    }
  }

  return (
    <Modal open onClose={busy ? () => undefined : onClose} title={`Cancel ${planName}?`}>
      <p className="text-sm text-neutral-600">{consequence(subscription)}</p>
      {error ? (
        <p role="alert" className="mt-4 text-sm text-danger">
          {error}
        </p>
      ) : null}
      <div className="mt-6 flex justify-end gap-2">
        {/* Moves the keyboard focus into the dialog, to the button that changes nothing. */}
        <Button autoFocus variant="secondary" size="sm" disabled={busy} onClick={onClose}>
          Keep subscription
        </Button>
        <Button variant="danger" size="sm" disabled={busy} onClick={() => void confirm()}>
          {busy ? "Canceling…" : "Cancel subscription"}
        </Button>
      </div>
    </Modal>
  );
}

/** The providers differ, see docs/features/payment-providers.md. */
function consequence({ provider, status, current_period_end: end }: Subscription): string {
  if (provider === "paypal") {
    return "PayPal ends the subscription at once, even if you have paid for longer. Nothing is refunded.";
  }
  if (status !== "active" && status !== "trialing") {
    return "It won't be renewed. It may end at once, because it isn't active.";
  }
  const until = end ? `, ${formatDate(end)}` : "";
  return `It won't be renewed. You can normally use the plan until the end of the current period${until}.`;
}

function failureText(error: unknown): string {
  if (error instanceof BillingApiError && error.status === 404) {
    return "This subscription is no longer running. Reload the page to see its state.";
  }
  const message = errorMessage(error);
  // The provider may have got the request although no answer came back.
  const uncertain =
    error instanceof TypeError || (error instanceof BillingApiError && error.status >= 500);
  return uncertain ? `${message} It isn't certain whether the subscription was canceled.` : message;
}
