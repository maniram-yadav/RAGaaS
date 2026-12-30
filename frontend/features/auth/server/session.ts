import { cookies } from "next/headers";

import type { AuthUser } from "../types";
import { BackendError, backendMe } from "./backend";
import { ACCESS_COOKIE, REFRESH_COOKIE } from "./cookies";

export type Session =
  | { status: "authenticated"; user: AuthUser }
  /** The access token is gone or rejected, but a refresh token may renew it. */
  | { status: "expired" }
  | { status: "anonymous" }
  /** The backend could not be asked. Not a sign-out. */
  | { status: "unavailable" };

/**
 * Resolves the current session by asking the backend (`GET /api/me`), so a
 * forged or revoked cookie is never trusted. Read-only: Server Components
 * cannot set cookies, so renewal is left to `SessionRefresher`.
 */
export async function getSession(): Promise<Session> {
  const store = await cookies();
  const accessToken = store.get(ACCESS_COOKIE)?.value;
  const withoutAccess: Session = {
    status: store.get(REFRESH_COOKIE)?.value ? "expired" : "anonymous",
  };
  if (!accessToken) return withoutAccess;

  try {
    return { status: "authenticated", user: await backendMe(accessToken) };
  } catch (error) {
    if (error instanceof BackendError && error.status === 401) return withoutAccess;
    console.error("auth: could not load the session", error);
    return { status: "unavailable" };
  }
}
