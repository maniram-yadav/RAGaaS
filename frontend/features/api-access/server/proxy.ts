import { NextResponse, type NextRequest } from "next/server";

import { backendUrl } from "../../auth/server/backend";
import { ACCESS_COOKIE } from "../../auth/server/cookies";
import { rejectCrossSite } from "../../auth/server/responses";
import { allowedBackendPath } from "./allowlist";

// Only these are copied, so cookies cannot cross in either direction.
const REQUEST_HEADERS = ["accept", "content-type"];
const RESPONSE_HEADERS = ["content-type", "retry-after"];

const BODY_METHODS = ["POST", "PUT"];

function pickHeaders(source: Headers, names: string[]): Headers {
  const picked = new Headers();
  for (const name of names) {
    const value = source.get(name);
    if (value !== null) picked.set(name, value);
  }
  return picked;
}

/** Same body shape as the backend's own errors, so callers handle one format. */
function failure(status: number, detail: string): NextResponse {
  return NextResponse.json({ detail }, { status });
}

/**
 * Sends an allowed request to the backend with the access cookie as its bearer
 * token. Both bodies are streamed. There is deliberately no total timeout: it
 * would cut off long answers and slow uploads.
 */
export async function forwardToBackend(request: NextRequest): Promise<Response> {
  const rejected = rejectCrossSite(request);
  if (rejected) return rejected;

  const url = new URL(request.url);
  const path = allowedBackendPath(request.method, url.pathname);
  if (!path) return failure(404, "Not Found");

  const accessToken = request.cookies.get(ACCESS_COOKIE)?.value;
  if (!accessToken) return failure(401, "Not authenticated");

  let response: Response;
  try {
    const headers = pickHeaders(request.headers, REQUEST_HEADERS);
    headers.set("Authorization", `Bearer ${accessToken}`);
    const init: RequestInit & { duplex: "half" } = {
      method: request.method,
      headers,
      body: BODY_METHODS.includes(request.method) ? request.body : null,
      duplex: "half", // Required by Node for a streamed request body.
      cache: "no-store",
      redirect: "error", // The token must not follow a redirect elsewhere.
      signal: request.signal, // Aborts when the browser disconnects.
    };
    response = await fetch(backendUrl(`${path}${url.search}`), init);
  } catch (error) {
    if (!request.signal.aborted) console.error("api: backend request failed", error);
    return failure(503, "The service is temporarily unavailable. Please try again.");
  }

  const headers = pickHeaders(response.headers, RESPONSE_HEADERS);
  // `no-transform` and `X-Accel-Buffering` stop compression and nginx from
  // holding back streamed chunks.
  headers.set("Cache-Control", "no-store, no-transform");
  headers.set("X-Accel-Buffering", "no");
  return new Response(response.body, { status: response.status, headers });
}
