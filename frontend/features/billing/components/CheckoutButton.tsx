"use client";

import Link from "next/link";
import { useEffect, useState } from "react";

import { Button } from "../../../components/ui/Button";
import { hardNavigate } from "../../auth/navigation";
import { errorMessage, startCheckout } from "../api";

/** Opens the payment provider's page for a plan. */
export function CheckoutButton({ planId, planName }: { planId: string; planName: string }) {
  const [pending, setPending] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // The browser's Back button can bring this page back just as it was left.
  useEffect(() => {
    const reset = (event: PageTransitionEvent) => {
      if (event.persisted) setPending(false);
    };
    window.addEventListener("pageshow", reset);
    return () => window.removeEventListener("pageshow", reset);
  }, []);

  async function handleClick() {
    setPending(true);
    setError(null);
    try {
      // Stays pending until the payment page replaces this one.
      hardNavigate(await startCheckout(planId));
    } catch (failure) {
      setError(errorMessage(failure));
      setPending(false);
    }
  }

  return (
    <div className="space-y-2">
      <Button className="w-full" disabled={pending} onClick={() => void handleClick()}>
        {pending ? "Opening payment page…" : `Choose ${planName}`}
      </Button>
      {error ? (
        <p role="alert" className="text-sm text-danger">
          {error}{" "}
          <Link href="/billing" className="underline">
            Go to billing
          </Link>
        </p>
      ) : null}
    </div>
  );
}
