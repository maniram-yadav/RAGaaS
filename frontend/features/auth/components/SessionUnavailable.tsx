"use client";

import { Button } from "../../../components/ui/Button";

/** The backend could not be reached, so the user may still be signed in. */
export function SessionUnavailable() {
  return (
    <div role="alert" className="space-y-4 p-8 text-sm text-neutral-700">
      <p>We couldn&apos;t reach the server to load your session.</p>
      <Button size="sm" onClick={() => window.location.reload()}>
        Try again
      </Button>
    </div>
  );
}
