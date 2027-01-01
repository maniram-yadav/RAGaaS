# Admin config UI

## Overview

The `/admin` page, where an administrator sees and changes the active database, file storage, LLM and their settings. No
change is sent before a preview has shown it: the "admin UI diff/preview before applying" mitigation of plan §15. It is
the frontend of the [admin config API](admin-config.md).

## Interfaces / contracts

All in `frontend/features/admin/`, shown by `app/(portal)/admin/page.tsx`:

- `settings.ts` — `SECTIONS`, the settings of the form, and the functions that turn edits into the preview
  (`pendingChanges`), its notes (`consequences`) and the request (`toPatch`).
- `api.ts` — `getConfig`, `updateConfig`, and `AdminApiError`, whose `problems` are the entries of a 422.
- `useAdminConfig.ts` — the stored configuration, the edits, and the preview.
- `components/` — `AdminConfig` (the form), `ChangePreview` (the dialog), `SelectField`.

`GET` and `PUT /admin/config` are on the allow-list of [`/api/backend`](api-access.md), which now accepts `PUT`.

### Behaviour worth knowing

- **Access:** only `role: "admin"` gets the "Administration" link and the form. That is for convenience: the backend checks
  the role at every request. No page grants the role; see [Limits](admin-config.md#limits).
- **Preview:** it loads the configuration again first, so "Current" is what is stored now, also if another administrator
  changed it since the page was opened. "Apply changes" sends exactly the changes listed. A change made by somebody
  else while the preview is open is still overwritten.
- **Notes in the preview** say what can't be undone easily, such as that a database switch needs an administrator's
  account in the new database. After saving, the backend's own `warnings` are shown.
- **Refused changes (422):** nothing is saved. Each message is shown at its field, and the edits stay. Whether a provider
  can be used, e.g. has an API key, is only known after "Apply changes", because the API has no dry run.
- **503 or a lost response:** part of the change may be saved. The page loads the configuration again and keeps only the
  edits that weren't saved.
- **Settings of other storage providers** are hidden, and edits of them aren't sent.
- **Payment provider:** only shown. The backend accepts only `stripe` so far (STORY-053), so there is nothing to choose yet.
- **Not in the form:** the embedding, vector store, retrieval, safety and ingestion settings. Change them through the API.

### Adding a provider

No endpoint lists the providers, so `SECTIONS` has a copy of their names. Add a new one to the `options` there, and its
own settings with `onlyFor`. An active provider that is missing there is still shown by its name. Payment needs a new
section in place of the text in `AdminConfig.tsx`.

## Config knobs

None of its own. It changes `db.active`, `storage.*`, and `llm.active`, `model`, `temperature` and `max_tokens` of
`system_config`. The number limits in `settings.ts` copy `backend/app/core/config_schema.py`.

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

- Location: `frontend/tests/features/admin/`
- Run with: `cd frontend && npm test -- tests/features/admin`
- `AdminPage.test.tsx` — the page with a fake network: preview, apply, cancel, a concurrent change, other roles,
  invalid values, 422, partly saved changes, lost responses, session renewal.
- The link is covered by `tests/features/auth/session-flow.test.tsx`, the route handler by
  `tests/features/api-access/proxy.test.ts`.
- The flow was also run once in Edge against a production build and the real backend, Celery worker, Postgres, Redis,
  Qdrant and MongoDB: an administrator switched from OpenAI to Anthropic, and the next chat answer came from the new
  provider and model. Only the OpenAI and Anthropic APIs were a fake HTTP server. That script is not in the repo; the
  Playwright suite is STORY-062.

## Story references

- STORY-051 — everything above. Builds on STORY-050 ([admin-config.md](admin-config.md)) and STORY-024
  ([auth-ui.md](auth-ui.md)).
