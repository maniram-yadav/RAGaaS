/**
 * Browser-side auth client. Calls this app's own `/api/auth/*` route handlers,
 * never the backend directly, so tokens stay in httpOnly cookies.
 */
import type { AuthErrorBody, LoginInput, SignupInput } from "./types";

const NETWORK_ERROR_MESSAGE = "We couldn't reach the server. Check your connection and try again.";

export class AuthApiError extends Error {
  constructor(
    message: string,
    /** HTTP status, or 0 if no response was received. */
    readonly status: number,
    readonly fields: Record<string, string> = {},
  ) {
    super(message);
    this.name = "AuthApiError";
  }
}

let queue: Promise<unknown> = Promise.resolve();

/**
 * Runs cookie-changing calls one at a time, across tabs. The backend accepts
 * each refresh token once, so two tabs refreshing together would otherwise
 * send the same one, and the loser's 401 would sign both out.
 * Web Locks need a secure context; without them this only covers one tab.
 */
function serialized<T>(task: () => Promise<T>): Promise<T> {
  if (typeof navigator !== "undefined" && navigator.locks) {
    return navigator.locks.request("ragaas-auth", task) as Promise<T>;
  }
  const result = queue.then(task);
  queue = result.catch(() => undefined);
  return result;
}

async function post(path: string, body?: unknown): Promise<void> {
  let response: Response;
  try {
    response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body ?? {}),
    });
  } catch {
    throw new AuthApiError(NETWORK_ERROR_MESSAGE, 0);
  }
  if (response.ok) return;

  const payload = (await response.json().catch(() => null)) as AuthErrorBody | null;
  throw new AuthApiError(
    payload?.error?.message ?? "Something went wrong. Please try again.",
    response.status,
    payload?.error?.fields,
  );
}

export function login(input: LoginInput): Promise<void> {
  return serialized(() => post("/api/auth/login", input));
}

/** Creates the account and signs in to it. */
export function signup(input: SignupInput): Promise<void> {
  return serialized(() => post("/api/auth/signup", input));
}

/** Rotates the token pair. Rejects with status 401 once the session is over. */
export function refreshSession(): Promise<void> {
  return serialized(() => post("/api/auth/refresh"));
}

export function logout(): Promise<void> {
  return serialized(() => post("/api/auth/logout"));
}
