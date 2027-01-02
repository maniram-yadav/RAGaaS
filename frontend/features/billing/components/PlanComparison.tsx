import Link from "next/link";

import { Card } from "../../../components/ui/Card";
import { formatMoney, planLimits } from "../format";
import { NOT_ALLOWED, isFree } from "../rules";
import type { Plan } from "../types";
import { CheckoutButton } from "./CheckoutButton";

/** What the visitor can do with a plan. */
export type Visitor = "signed-out" | "buyer" | "not-allowed";

interface PlanComparisonProps {
  plans: Plan[] | null;
  visitor: Visitor;
}

export function PlanComparison({ plans, visitor }: PlanComparisonProps) {
  if (!plans) {
    return (
      <p role="alert" className="text-center text-sm text-danger">
        The plans can&apos;t be loaded right now. Please reload the page in a moment.
      </p>
    );
  }
  if (plans.length === 0) {
    return <p className="text-center text-neutral-600">There are no plans to choose from yet.</p>;
  }
  return (
    <div className="space-y-6">
      <div className="grid gap-6 sm:grid-cols-3">
        {plans.map((plan) => (
          <Card key={plan.id} title={plan.name} className="flex flex-col">
            <p className="text-foreground">
              <span className="text-2xl font-semibold">
                {formatMoney(plan.price_cents, plan.currency)}
              </span>{" "}
              per {plan.interval}
            </p>
            <ul className="mb-6 mt-4 flex-1 list-disc space-y-1 pl-5 text-sm text-neutral-600">
              {planLimits(plan).map((limit) => (
                <li key={limit}>{limit}</li>
              ))}
            </ul>
            <PlanAction plan={plan} visitor={visitor} />
          </Card>
        ))}
      </div>
      <p className="text-center text-sm text-neutral-600">{NOTES[visitor]}</p>
    </div>
  );
}

const NOTES: Record<Visitor, string> = {
  "signed-out": "To buy a plan, sign up or log in first, then come back to this page.",
  buyer:
    "You pay on the payment provider's page. Your plan starts once the provider has confirmed the payment.",
  "not-allowed": NOT_ALLOWED,
};

function PlanAction({ plan, visitor }: { plan: Plan; visitor: Visitor }) {
  if (visitor === "signed-out") {
    return (
      <Link
        href="/signup"
        className="inline-flex items-center justify-center rounded-md bg-brand-600 px-4 py-2 text-base font-medium text-white transition-colors hover:bg-brand-700"
      >
        Sign up
      </Link>
    );
  }
  if (isFree(plan)) {
    return <p className="text-sm text-neutral-600">Applies while you have no paid plan.</p>;
  }
  return visitor === "buyer" ? <CheckoutButton planId={plan.id} planName={plan.name} /> : null;
}
