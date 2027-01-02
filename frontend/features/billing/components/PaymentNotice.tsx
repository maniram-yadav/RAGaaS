import { Button } from "../../../components/ui/Button";
import type { Subscription } from "../types";
import type { Payment } from "../useSubscriptions";

interface PaymentNoticeProps {
  payment: Payment;
  /** Whether the customer left the payment page without paying. */
  canceled: boolean;
  running: Subscription[];
  onCheckAgain: () => void;
}

/** What came of the visit to the payment page. Says that a plan is active only if the API does. */
export function PaymentNotice({ payment, canceled, running, onCheckAgain }: PaymentNoticeProps) {
  const active = running.find(({ status }) => status === "active" || status === "trialing");
  return (
    <div role="status" className="text-sm text-foreground">
      {canceled ? <p>You left the payment page without buying a plan.</p> : null}
      {payment === "waiting" ? (
        <p>Waiting for the payment provider to confirm your payment. This can take a moment…</p>
      ) : null}
      {payment === "late" ? (
        <div className="space-y-2">
          <p>
            The payment provider hasn&apos;t confirmed your payment yet. If you have paid, please
            don&apos;t pay again: your plan appears here as soon as the confirmation arrives.
          </p>
          <Button variant="secondary" size="sm" onClick={onCheckAgain}>
            Check again
          </Button>
        </div>
      ) : null}
      {payment === "confirmed" && active ? (
        <p className="text-success">
          Thank you! Your {active.plan.name ? `${active.plan.name} ` : ""}subscription is active.
        </p>
      ) : null}
    </div>
  );
}
