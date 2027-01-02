/** Server-side client for the backend, mainly its auth API (backend/app/api/auth.py). */
import type { AuthUser, LoginInput, SignupInput } from "../types";

const TIMEOUT_MS = 10_000;

export interface TokenPair {
  access_token: string;
  refresh_token: string;
}

/** The backend answered with a non-2xx status. */
export class BackendError extends Error {
  constructor(
    readonly status: number,
    /** FastAPI's `detail`: a string, or a list of validation errors for a 422. */
    readonly detail: unknown,
  ) {
    super(`Backend responded with ${status}`);
    this.name = "BackendError";
  }
}

export function backendUrl(path: string): string {
  return `${process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://localhost:8000"}${path}`;
}

export async function request(path: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(backendUrl(path), {
    ...init,
    cache: "no-store",
    signal: AbortSignal.timeout(TIMEOUT_MS),
  });
  if (!response.ok) {
    const body = (await response.json().catch(() => null)) as { detail?: unknown } | null;
    throw new BackendError(response.status, body?.detail);
  }
  return response;
}

function postJson(path: string, body: unknown): Promise<Response> {
  return request(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
}

export async function backendSignup(input: SignupInput): Promise<AuthUser> {
  return (await postJson("/api/auth/signup", input)).json();
}

/** Login takes an OAuth2 password form, with the email sent as `username`. */
export async function backendLogin({ email, password }: LoginInput): Promise<TokenPair> {
  const response = await request("/api/auth/login", {
    method: "POST",
    body: new URLSearchParams({ username: email, password }),
  });
  return response.json();
}

export async function backendRefresh(refreshToken: string): Promise<TokenPair> {
  return (await postJson("/api/auth/refresh", { refresh_token: refreshToken })).json();
}

export async function backendLogout(refreshToken: string): Promise<void> {
  await postJson("/api/auth/logout", { refresh_token: refreshToken });
}

export async function backendMe(accessToken: string): Promise<AuthUser> {
  const response = await request("/api/me", {
    headers: { Authorization: `Bearer ${accessToken}` },
  });
  return response.json();
}
