# Chat UI

## Overview

The authenticated `/chat` page: upload documents, see when they are ready, ask a question and watch the answer
arrive as Markdown with its sources. Implements the chat part of plan §9 in `frontend/features/chat/`. It joins the
[streaming chat endpoint](chat-endpoint.md#streaming) and the [document endpoints](document-upload.md) through
[`apiFetch`](api-access.md). Answers from spreadsheets show which file, sheet and columns they come from.

## Interfaces / contracts

- `app/(portal)/chat/page.tsx` — the page: `ChatWindow` beside `DocumentPanel`.
- `api.ts` — `streamAnswer` (async generator of the backend's events; its last is always `done`, anything else
  throws), `listDocuments`, `uploadDocument`, `ChatApiError`, and `errorMessage` for text to show the user.
- `sse.ts` — `readServerSentEvents`, needed because `EventSource` cannot send a `POST`.
- `useChat.ts` — the turns of one conversation, `ask` and `retry`.
- `useDocuments.ts` — the document list and the upload queue.
- `uploadValidation.ts` — `validateUpload`, the check before sending.
- `components/Markdown.tsx` — `react-markdown` with `remark-gfm` and `rehype-highlight`. Its `spreadsheet` prop gives
  tables the look of spreadsheet results.
- `components/SpreadsheetBadge.tsx` — the badge, and `isCitedSpreadsheet`, which decides whether a source gets one.
- `features/api-access/apiUpload.ts` — `apiUpload`, see [api-access.md](api-access.md).

### Behaviour worth knowing

- **Sources:** the stored answer already ends with a "Sources" list, so it is not shown a second time from the
  `sources` field. Both arrive with `done`, which replaces the streamed text.
- **Spreadsheet answers** are recognized by a cited source whose [`table`](chat-endpoint.md#sources-from-spreadsheets)
  isn't null, never by the file name or the text. Uncited sources get no badge, as they aren't in the "Sources" list
  either. All other answers look as they did before, including spreadsheet answers whose source has no `table`.
  - **Badge**, below the answer: `[1] From spreadsheet orders.xlsx, sheet “Orders 2024”, column “Revenue”`. The sheet is
    left out for CSV files, and the columns if there are none. After four columns it says "and 3 more", a button that
    shows the rest.
  - **Table:** more rows or columns than fit scroll inside a box that can be focused, below a header that stays visible.
  - These answers have no `delta`, so "Searching your documents…" is shown until the complete answer arrives.
- **Untrusted output:** answers can repeat text from any document. Raw HTML is shown as text (never add
  `rehype-raw`), and images are replaced by their alt text, because loading one would let a manipulated answer send
  data to any server through its URL.
- **Failures:** a partial answer stays visible, marked as incomplete. "Try again" repeats the question in the same
  conversation, so the stored history then has it twice. If the conversation was deleted, it starts a new one.
- **Leaving the page** aborts the answer, which also stops the model. Uploads continue unless the page is reloaded.
- **Conversations are not listed or reopened.** Reloading starts a new one; the earlier ones stay stored.
- **Uploads** are sent one at a time. After 100% the server still has to store the file.
- **Status:** the list is polled while a document is being processed, after 2 s at first and at most every 10 s.
- **`.xlsx` and `.csv`** become ready, and questions about them are answered with a [table](tabular-answer-modes.md#in-chat).
- **Failure reasons:** the API does not return `error_reason`, so the page cannot say why a document failed.

## Config knobs

None of its own. `ALLOWED_EXTENSIONS` and `MAX_UPLOAD_SIZE_BYTES` in `uploadValidation.ts` copy the **defaults** of
`system_config.ingestion.allowed_extensions` and `max_upload_size_bytes`; no endpoint exposes the active values.
Stricter backend settings still work, because its `413` and `415` are shown. If the settings are relaxed, change the
constants too, or the page keeps refusing those files.

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

- Location: `frontend/tests/features/chat/`
- Run with: `cd frontend && npm test -- tests/features/chat`
- `ChatPage.test.tsx` — the page with a fake network: streaming, sources, retry, lost connections, upload progress,
  statuses, `413`/`415`, session renewal.
- `api.test.ts` — event parsing, error responses, the upload limits.
- `SpreadsheetAnswer.test.tsx` — the page with a spreadsheet answer that has no `delta`; every badge text; which answers
  get no badge.
- `Markdown.test.tsx` — tables, code, unfinished Markdown, no HTML, script URLs or images.
- The flow was also run once in Edge against a production build and the real backend, Celery worker, Postgres, Redis,
  Qdrant and MongoDB. Only the OpenAI API was a fake HTTP server. That script is not in the repo; the Playwright suite
  is STORY-062.
- STORY-034 was checked the same way with two real `.xlsx` uploads: a sum, listed rows, a row count, a table too large
  for its box, and a text document. The layout is only covered by this check, as jsdom has none.

## Story references

- STORY-025 — chat UI (this doc). Builds on STORY-023/024A ([chat-endpoint.md](chat-endpoint.md)) and STORY-024B
  ([api-access.md](api-access.md)).
- STORY-034 — spreadsheet badges and tables. Builds on STORY-033/033A ([tabular-answer-modes.md](tabular-answer-modes.md)).
