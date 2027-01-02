"use client";

import { useEffect, useState } from "react";

import { errorMessage, listSubscriptions } from "./api";
import { isRunning } from "./rules";
import type { Subscription } from "./types";

const POLL_MS = 3_000;
const MAX_CHECKS = 20;

/**
 * After a payment: `waiting` for the webhook that reports it, `late` if it didn't
 * come within a minute, `confirmed` once the API lists a running subscription.
 */
export type Payment = "none" | "waiting" | "late" | "confirmed";

/**
 * Loads the subscriptions. If `paid`, loads them again until one is running: coming
 * back from the payment page proves nothing. There was none before, as the backend
 * refuses a checkout then.
 */
export function useSubscriptions(paid: boolean) {
  const [subscriptions, setSubscriptions] = useState<Subscription[] | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [payment, setPayment] = useState<Payment>(paid ? "waiting" : "none");
  const [run, setRun] = useState({ untilRunning: paid });

  useEffect(() => {
    let stopped = false;
    let timer: ReturnType<typeof setTimeout> | undefined;

    async function check(attempt: number) {
      try {
        const loaded = await listSubscriptions();
        if (stopped) return;
        setSubscriptions(loaded);
        setLoadError(null);
        if (run.untilRunning && loaded.some(isRunning)) {
          setPayment("confirmed");
          return;
        }
      } catch (error) {
        if (stopped) return;
        setLoadError(errorMessage(error));
      }
      if (!run.untilRunning) return;
      if (attempt < MAX_CHECKS) timer = setTimeout(() => void check(attempt + 1), POLL_MS);
      else setPayment("late");
    }

    void check(1);
    return () => {
      stopped = true;
      clearTimeout(timer);
    };
  }, [run]);

  function reload() {
    const untilRunning = payment === "waiting" || payment === "late";
    setLoadError(null);
    if (untilRunning) setPayment("waiting");
    setRun({ untilRunning });
  }

  return { subscriptions, loadError, payment, reload, forgetPayment: () => setPayment("none") };
}
