"use client";

import { useState } from "react";

import { Button } from "../../../components/ui/Button";
import { useAuth } from "../AuthProvider";

export function UserMenu() {
  const { user, logout } = useAuth();
  const [pending, setPending] = useState(false);
  const [failed, setFailed] = useState(false);

  async function handleLogout() {
    setPending(true);
    setFailed(false);
    try {
      await logout();
    } catch {
      setFailed(true);
      setPending(false);
    }
  }

  return (
    <div className="space-y-2 text-sm">
      <p className="truncate font-medium text-foreground">{user.name}</p>
      <p className="truncate text-neutral-600">{user.email}</p>
      <Button variant="secondary" size="sm" disabled={pending} onClick={handleLogout}>
        {pending ? "Logging out…" : "Log out"}
      </Button>
      {failed ? (
        <p role="alert" className="text-danger">
          Log out failed. Please try again.
        </p>
      ) : null}
    </div>
  );
}
