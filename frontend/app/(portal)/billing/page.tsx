import type { Metadata } from "next";

import { Billing } from "../../../features/billing/components/Billing";

export function generateMetadata(): Metadata {
  return { title: "Billing — RAGaaS", robots: { index: false, follow: false } };
}

interface BillingPageProps {
  searchParams: Promise<{ checkout?: string | string[] }>;
}

/** Also where the payment page sends the customer back (the backend's `BILLING_RETURN_URL`). */
export default async function BillingPage({ searchParams }: BillingPageProps) {
  const { checkout } = await searchParams;
  return (
    <div className="max-w-3xl space-y-6">
      <h1 className="text-2xl font-bold text-foreground">Billing</h1>
      <Billing checkout={checkout === "success" || checkout === "canceled" ? checkout : null} />
    </div>
  );
}
