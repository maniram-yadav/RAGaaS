import { NextResponse, type NextRequest } from "next/server";

import type { AuthErrorBody } from "../types";
import { BackendError } from "./backend";

export function errorResponse(
  status: number,
  message: string,
  fields?: Record<string, string>,
): NextResponse<AuthErrorBody> {
  return NextResponse.json({ error: { message, ...(fields && { fields }) } }, { status });
}

/**
 * Rejects cross-site calls, so another site cannot sign a visitor in or out.
 * Browsers set `Sec-Fetch-Site` themselves and pages cannot forge it.
 */
export function rejectCrossSite(request: NextRequest): NextResponse | null {
  const site = request.headers.get("sec-fetch-site");
  return site === null || site === "same-origin"
    ? null
    : errorResponse(403, "Cross-site requests are not allowed.");
}

/** Reads the named string fields from a JSON body, or null if any is missing. */
export async function readFields<K extends string>(
  request: NextRequest,
  names: readonly K[],
): Promise<Record<K, string> | null> {
  const body = (await request.json().catch(() => null)) as Record<string, unknown> | null;
  if (body === null || typeof body !== "object") return null;
  if (names.some((name) => typeof body[name] !== "string")) return null;
  return Object.fromEntries(names.map((name) => [name, body[name]])) as Record<K, string>;
}

/** FastAPI 422 `detail` items look like `{ loc: ["body", "email"], msg: "..." }`. */
function validationFields(detail: unknown): Record<string, string> {
  if (!Array.isArray(detail)) return {};
  const fields: Record<string, string> = {};
  for (const item of detail) {
    const name = item?.loc?.at?.(-1);
    if (typeof name === "string" && typeof item.msg === "string") {
      // The login form calls the email `username`.
      fields[name === "username" ? "email" : name] ??= item.msg;
    }
  }
  return fields;
}

/** Turns a failed backend call into a response that is safe to show the user. */
export function backendFailureResponse(
  error: unknown,
  messages: Partial<Record<number, string>> = {},
): NextResponse<AuthErrorBody> {
  if (error instanceof BackendError) {
    const message = messages[error.status];
    if (message) return errorResponse(error.status, message);
    if (error.status === 422) {
      return errorResponse(
        422,
        "Please check the highlighted fields.",
        validationFields(error.detail),
      );
    }
  }
  console.error("auth: backend request failed", error);
  return errorResponse(503, "The service is temporarily unavailable. Please try again.");
}
