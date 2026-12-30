import type { NextResponse } from "next/server";

import type { TokenPair } from "./backend";

export const ACCESS_COOKIE = "ragaas_access";
export const REFRESH_COOKIE = "ragaas_refresh";

const COOKIE_OPTIONS = {
  httpOnly: true,
  sameSite: "lax",
  path: "/",
  // Browsers accept Secure cookies on http://localhost, but not on other plain-HTTP hosts.
  secure: process.env.NODE_ENV === "production",
} as const;

/**
 * Token lifetime in seconds, so the cookie expires with its token. Uses
 * `exp - iat` rather than this server's clock, which may differ from the
 * backend's. The signature is not checked: only the backend can do that.
 */
export function tokenLifetimeSeconds(token: string): number | undefined {
  try {
    const claims = JSON.parse(Buffer.from(token.split(".")[1], "base64url").toString());
    const lifetime = claims.exp - claims.iat;
    return Number.isFinite(lifetime) && lifetime > 0 ? lifetime : undefined;
  } catch {
    return undefined;
  }
}

export function setSessionCookies(response: NextResponse, tokens: TokenPair): void {
  response.cookies.set(ACCESS_COOKIE, tokens.access_token, {
    ...COOKIE_OPTIONS,
    maxAge: tokenLifetimeSeconds(tokens.access_token),
  });
  response.cookies.set(REFRESH_COOKIE, tokens.refresh_token, {
    ...COOKIE_OPTIONS,
    maxAge: tokenLifetimeSeconds(tokens.refresh_token),
  });
}

export function clearSessionCookies(response: NextResponse): void {
  response.cookies.set(ACCESS_COOKIE, "", { ...COOKIE_OPTIONS, maxAge: 0 });
  response.cookies.set(REFRESH_COOKIE, "", { ...COOKIE_OPTIONS, maxAge: 0 });
}
