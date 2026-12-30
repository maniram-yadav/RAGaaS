"use client";

import { createContext, useContext, useMemo, type ReactNode } from "react";

import { logout } from "./api";
import { hardNavigate } from "./navigation";
import type { AuthUser } from "./types";

interface AuthContextValue {
  user: AuthUser;
  /** Ends the session and goes to `/login`. Rejects if the request fails. */
  logout: () => Promise<void>;
}

const AuthContext = createContext<AuthContextValue | null>(null);

/** Gives the (portal) route group the user its layout guard resolved on the server. */
export function AuthProvider({ user, children }: { user: AuthUser; children: ReactNode }) {
  const value = useMemo<AuthContextValue>(
    () => ({
      user,
      logout: async () => {
        await logout();
        // A full page load drops Next's client cache, which still holds portal pages.
        hardNavigate("/login");
      },
    }),
    [user],
  );
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth(): AuthContextValue {
  const value = useContext(AuthContext);
  if (!value) throw new Error("useAuth must be used inside the (portal) route group");
  return value;
}
