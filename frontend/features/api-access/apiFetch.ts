/**
 * Browser-side access to the backend's chat, conversation, document,
 * admin and billing endpoints, through this app's `/api/backend/*` route handler.
 */
import { AuthApiError, refreshSession } from "../auth/api";
import { hardNavigate } from "../auth/navigation";

export interface ApiFetchInit extends Omit<RequestInit, "body"> {
  /** Not a stream: the body is sent again if the session has to be renewed. */
  body?: Exclude<BodyInit, ReadableStream> | null;
}

let renewal: Promise<void> | null = null;

/** Requests that fail together share one renewal. */
function renewSession(): Promise<void> {
  renewal ??= refreshSession().finally(() => {
    renewal = null;
  });
  return renewal;
}

function endSession(): never {
  hardNavigate("/login");
  throw new AuthApiError("Your session has ended. Please log in again.", 401);
}

/**
 * Resolves with the response of `send`, whatever its status, except for a 401:
 * that renews the session and sends once more. If the session is over, the user
 * is sent to `/login` and this throws. An outage during renewal also throws an
 * `AuthApiError` (status 0 or 503) but leaves the user where they are.
 */
export async function withSessionRenewal(send: () => Promise<Response>): Promise<Response> {
  const response = await send();
  if (response.status !== 401) return response;

  try {
    await renewSession();
  } catch (error) {
    if (error instanceof AuthApiError && error.status === 401) endSession();
    throw error;
  }

  const retried = await send();
  if (retried.status === 401) endSession();
  return retried;
}

/**
 * `fetch` for a backend path without its `/api` prefix, e.g. `/documents`,
 * with the session handling of `withSessionRenewal`.
 */
export function apiFetch(path: `/${string}`, init?: ApiFetchInit): Promise<Response> {
  return withSessionRenewal(() => fetch(`/api/backend${path}`, init));
}
