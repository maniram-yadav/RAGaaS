import type { Metadata } from "next";
import Link from "next/link";

import { getSession, type Session } from "../../../features/auth/server/session";
import { PlanComparison, type Visitor } from "../../../features/billing/components/PlanComparison";
import { canManageBilling } from "../../../features/billing/rules";
import { getPlans } from "../../../features/billing/server/plans";

// The backend has the prices, and it isn't there during the build.
export const dynamic = "force-dynamic";

export function generateMetadata(): Metadata {
  return {
    title: "Pricing — RAGaaS",
    description: "Compare the RAGaaS plans: prices, documents and chat tokens per month.",
    openGraph: {
      title: "Pricing — RAGaaS",
      description: "Compare the RAGaaS plans.",
      type: "website",
    },
  };
}

function visitorOf(session: Session): Visitor {
  if (session.status === "anonymous") return "signed-out";
  // Without a user, the session may still be renewed by the first request of the button.
  if (session.status !== "authenticated") return "buyer";
  return canManageBilling(session.user) ? "buyer" : "not-allowed";
}

export default async function PricingPage() {
  const [session, plans] = await Promise.all([getSession(), getPlans()]);
  const visitor = visitorOf(session);
  return (
    <div className="space-y-8">
      <div className="text-center">
        <h1 className="text-3xl font-bold text-foreground">Pricing</h1>
        <p className="mt-2 text-neutral-600">Choose the plan that fits your documents and usage.</p>
        {visitor === "buyer" ? (
          <Link href="/billing" className="mt-2 inline-block text-sm text-brand-600">
            Your subscription and invoices
          </Link>
        ) : null}
      </div>
      <PlanComparison plans={plans} visitor={visitor} />
    </div>
  );
}
