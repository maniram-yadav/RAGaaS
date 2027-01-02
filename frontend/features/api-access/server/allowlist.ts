const PREFIX = "/api/backend/";
const ID = "[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}";

/** Everything browser code may reach (backend/app/api/{documents,chat,admin,billing}.py). Not the webhooks. */
const ALLOWED: ReadonlyArray<readonly [method: string, path: RegExp]> = [
  ["GET", /^documents$/],
  ["POST", /^documents\/upload$/],
  ["GET", new RegExp(`^documents/${ID}$`)],
  ["DELETE", new RegExp(`^documents/${ID}$`)],
  ["GET", /^conversations$/],
  ["GET", new RegExp(`^conversations/${ID}$`)],
  ["DELETE", new RegExp(`^conversations/${ID}$`)],
  ["POST", new RegExp(`^chat/(?:${ID}/)?message(?:/stream)?$`)],
  ["GET", /^admin\/config$/],
  ["PUT", /^admin\/config$/],
  ["GET", /^billing\/subscriptions$/],
  ["POST", /^billing\/checkout-session$/],
  ["POST", /^billing\/cancel$/],
];

/**
 * Maps `/api/backend/documents` to the backend's `/api/documents`, or returns
 * null if the call is not allowed. Takes the pathname as sent, not decoded:
 * no allowed path contains a `%`, so encoded variants never match.
 */
export function allowedBackendPath(method: string, pathname: string): string | null {
  if (!pathname.startsWith(PREFIX)) return null;
  const path = pathname.slice(PREFIX.length);
  return ALLOWED.some(([allowedMethod, pattern]) => allowedMethod === method && pattern.test(path))
    ? `/api/${path}`
    : null;
}
