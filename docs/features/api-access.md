# API access (authenticated calls from the browser)

## Overview

Lets browser code call the backend's chat, conversation, document, admin config and billing endpoints without ever
seeing the access token. `apiFetch` calls a Next.js route handler on the page's own origin; the handler reads the
httpOnly cookie set by [auth-ui.md](auth-ui.md) and forwards the request with a bearer token. Supports the
streaming chat and upload UI of plan §9.

## Interfaces / contracts

**`apiFetch(path, init)`** (`frontend/features/api-access/apiFetch.ts`) — `fetch` for a backend path without
its `/api` prefix:

```ts
const documents = await (await apiFetch("/documents")).json();

const form = new FormData();
form.append("file", file); // Do not set Content-Type: the browser adds the boundary.
await apiFetch("/documents/upload", { method: "POST", body: form });

const response = await apiFetch("/chat/message/stream", {
  method: "POST",
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify({ message }),
  signal: controller.signal, // Aborting also stops the backend request.
});
const reader = response.body!.pipeThrough(new TextDecoderStream()).getReader();
```

- Resolves with the backend's response whatever its status, so check `response.ok`. Error bodies are the
  backend's (`{ "detail": ... }`); the handler's own 401, 404 and 503 use the same shape.
- On a `401` it renews the session once and sends the request again, body included. Requests that expire
  together share one renewal. The body cannot be a `ReadableStream`, which could not be sent twice.
- If the session is over, it goes to `/login` and throws `AuthApiError` with status 401.
- If renewal fails only because of an outage, it throws `AuthApiError` (status 0 or 503) and stays on the
  page. The cookies are still valid, and this is how `SessionRefresher` treats an outage too.
- Network failures and aborts reject as they do with `fetch`.
- `fetch` reports no upload progress; use `apiUpload` for that.

**`apiUpload(path, form, onProgress)`** (`apiUpload.ts`) — posts a form with the same session handling, but through
`XMLHttpRequest`. `onProgress` gets the share sent, from 0 to 1, and starts again if the session is renewed.

**`/api/backend/[...path]`** (`frontend/app/api/backend/`, logic in `features/api-access/server/`)

- `allowlist.ts` lists the reachable methods and paths; anything else is a `404`. **A new backend endpoint
  must be added there.** Matching uses the path as sent, with ids required to be UUIDs, so `..` and
  percent-encoded variants never match.
- Requests carry only `Accept`, `Content-Type` and the bearer token to the backend. Responses carry only
  `Content-Type` and `Retry-After` back. Cookies never cross, and redirects are not followed.
- Both bodies are streamed. A client disconnect aborts the backend request. There is no total timeout; Node's
  own `fetch` still gives up after 5 minutes without any data.
- Requests from other sites are rejected with STORY-024's `rejectCrossSite`, for every method.
- Responses are sent with `no-transform` and `X-Accel-Buffering: no`, so compression and nginx do not hold
  back streamed chunks.

## Config knobs

- `NEXT_PUBLIC_API_BASE_URL` (existing) — backend base URL, used as described in [auth-ui.md](auth-ui.md).

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

- Location: `frontend/tests/features/api-access/`
- Run with: `cd frontend && npm test -- tests/features/api-access`
- `proxy.test.ts` — the real route handler against a fake backend on a real socket: allow-list, cross-site
  checks, header filtering, and incremental delivery and disconnects in both directions.
- `apiFetch.test.ts` — renewal, the single retry with its body, `/login`, and outages.

## Story references

- STORY-024B — authenticated server-side API access (this doc). Builds on STORY-024
  ([auth-ui.md](auth-ui.md)).
- STORY-025 — `apiUpload`, covered by the tests of [chat-ui.md](chat-ui.md).
- STORY-051 — `PUT`, and the admin config endpoint, see [admin-config-ui.md](admin-config-ui.md).
- STORY-058 — the billing endpoints, see [billing-ui.md](billing-ui.md).
