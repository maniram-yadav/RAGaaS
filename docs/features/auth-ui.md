# Auth UI (login, signup, session)

## Overview

Working login and signup pages, a session guard for the `(portal)` route group, and logout, all backed by
the auth API described in [auth.md](auth.md). Implements the frontend side of plan §4.9 and §9
(`features/auth/`). The browser never sees a token: it calls Next.js route handlers on its own origin, and
those call the backend and keep the token pair in httpOnly cookies. No backend change was needed.

## Interfaces / contracts

**Route handlers** (`frontend/app/api/auth/*/route.ts`), all `POST` with a JSON body. Errors are
`{ "error": { "message", "fields"? } }`.

| Route | Body | Success | Notes |
|---|---|---|---|
| `/api/auth/signup` | `name`, `email`, `password` | `201` | Creates the account, then logs in to it (backend signup returns no tokens) |
| `/api/auth/login` | `email`, `password` | `204` | Sent to the backend as an OAuth2 form, email as `username` |
| `/api/auth/refresh` | none | `204` | `401` clears the cookies; an outage (`503`) keeps them |
| `/api/auth/logout` | none | `204` | Revokes the refresh token; clears the cookies even if that fails |

**`features/auth/`**

- `api.ts` — browser client: `login`, `signup`, `logout`, `refreshSession`; failures throw `AuthApiError`
  (`status`, `fields`).
- `validation.ts` — `validateLogin`, `validateSignup`, `normalizeEmail`. Limits mirror the backend's
  `SignupRequest`: password 8–128 and name 1–255 characters.
- `AuthProvider.tsx` — `AuthProvider` and `useAuth()` (`user`, `logout`), available inside `(portal)`.
- `components/` — `LoginForm`, `SignupForm`, `UserMenu`, `SessionRefresher`, `SessionUnavailable`.
- `server/session.ts` — `getSession()`, which returns `authenticated` (with the user), `expired`,
  `anonymous` or `unavailable`. `server/cookies.ts` and `server/backend.ts` hold the cookie and backend
  calls.

## Session design

- **Cookies**: `ragaas_access` and `ragaas_refresh`, both httpOnly, `SameSite=Lax`, `Path=/`, and `Secure`
  in production builds. Each expires with its token. httpOnly means a script injected into the page cannot
  read the tokens, which `localStorage` would allow.
- **Production needs HTTPS.** Browsers drop `Secure` cookies on plain HTTP, except on `localhost`.
- **Guard**: `app/(portal)/layout.tsx` asks the backend (`GET /api/me`) on each full load, so a forged or
  revoked cookie is not trusted. No session redirects to `/login`; an unreachable backend shows a retry
  message instead of signing the user out.
- **Renewal**: a Server Component cannot set cookies, so when the access token has expired the guard
  renders `SessionRefresher`, which calls `/api/auth/refresh` and re-renders the same URL.
- **Single-use refresh tokens**: the backend accepts each one once, so two tabs renewing together could
  sign each other out. `api.ts` uses a Web Lock to run these calls one at a time across tabs. Web Locks
  need HTTPS or `localhost`; elsewhere only calls within one tab are ordered.
- **Cross-site requests** to the route handlers are rejected using the `Sec-Fetch-Site` header.

### For later portal stories

- Next does not re-run a layout on client-side navigation. A page or handler that loads tenant data must
  handle a `401` itself; call `refreshSession()` and retry.
- Browser code cannot attach the access token, so calls to other backend endpoints (chat, documents) need a
  server-side hop that reads `ragaas_access`. This story does not provide one.

## Config knobs

- `NEXT_PUBLIC_API_BASE_URL` (existing) — backend base URL, default `http://localhost:8000`. Only the
  Next.js server uses it here, so it must be reachable from that server rather than from the browser. If it
  is set during `next build`, its value is fixed into the build.
- The backend's `JWT_ACCESS_TOKEN_EXPIRE_MINUTES` and `JWT_REFRESH_TOKEN_EXPIRE_DAYS` set the cookie
  lifetimes, which are read from the tokens.

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

- Location: `frontend/tests/features/auth/`, plus the page tests in `frontend/tests/app/`.
- Run with: `cd frontend && npm test -- tests/features/auth`
- `session-flow.test.tsx` — the acceptance flow (signup, portal, renewal, logout) and failure cases through
  the real route handlers and portal guard, against `fake-backend.ts`, an in-memory copy of the auth API.
- `components.test.tsx` — forms, `SessionRefresher`, `AuthProvider`, `UserMenu`.
- `validation.test.ts` — the limits mirrored from the backend.
- The flow was also run once in a real browser (Edge) against a production build and the real backend with
  Postgres and Redis, including two tabs renewing at once and the Back button after logout. That script is
  not in the repo; the Playwright suite is STORY-062.

## Story references

- STORY-024 — auth pages wired to the API (this doc). Builds on STORY-006 ([auth.md](auth.md)) and
  STORY-007 ([app-shell-seo.md](app-shell-seo.md)).
