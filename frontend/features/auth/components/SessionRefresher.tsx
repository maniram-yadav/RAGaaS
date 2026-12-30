"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { AuthApiError, refreshSession } from "../api";
import { SessionUnavailable } from "./SessionUnavailable";

/**
 * Shown by the portal guard in place of the page when the access token has
 * expired. Renews the session, then re-renders the same URL.
 */
export function SessionRefresher() {
  const router = useRouter();
  const [failed, setFailed] = useState(false);

  const refresh = useCallback(async () => {
    try {
      await refreshSession();
      router.refresh();
    } catch (error) {
      if (error instanceof AuthApiError && error.status === 401) router.replace("/login");
      else setFailed(true);
    }
  }, [router]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  if (failed) return <SessionUnavailable />;
  return (
    <p role="status" className="p-8 text-sm text-neutral-600">
      Restoring your session…
    </p>
  );
}
