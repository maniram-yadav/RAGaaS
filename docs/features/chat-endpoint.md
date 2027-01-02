# Chat endpoint

## Overview

Answers a question from the organization's documents and keeps the conversation: `POST /api/chat/message` checks the
message with the [safety pipeline](safety-pipeline.md), has the handler for its intent answer it, normally with
[retrieval](retrieval.md) and the [generation chain](generation-chain.md), and stores both turns through the
[conversation repository](conversation-repository.md). This is v1 of the chat part of plan §4.5/§7. Questions
about spreadsheets get [tabular answers](tabular-answer-modes.md#in-chat).

## Interfaces / contracts

Every route needs a bearer token.

| Route | Result |
|---|---|
| `POST /api/chat/message` | `201`; starts a conversation and answers |
| `POST /api/chat/{conversation_id}/message` | `201`; answers in that conversation |
| `POST /api/chat/message/stream` | `200`; like the first, [streamed](#streaming) |
| `POST /api/chat/{conversation_id}/message/stream` | `200`; like the second, streamed |
| `GET /api/conversations` | the caller's conversations, last active first, not paginated |
| `GET /api/conversations/{id}` | one conversation with its `messages`, oldest first |
| `DELETE /api/conversations/{id}` | `204`; also deletes the messages |

The request body is `{"message": "..."}`. The answer is `{"conversation_id", "message"}`, where `message` has the
same shape as in the history: `id`, `role`, `content_markdown`, `sources`, `tokens_used`, `latency_ms`, `created_at`.

- `app.domain.chat.ChatService(repository, pipeline, router, top_k)` — with a `SafetyPipelineRunner` and a
  `MessageRouter`; `send_message(org_id, user_id, text, conversation_id=None)`, and `stream_message` with the same
  parameters.
- `app.domain.chat.MessageRejectedError` — the pipeline refused the message; carries the `Rejection`.
- `app.domain.chat.AnswerStream` — returned by `stream_message` once the question is stored: `conversation_id` and
  `pieces`, which yields raw text and finally the stored `Message`.
- `app.domain.chat.ConversationService(repository)` — `list_conversations`, `get_conversation`, `delete_conversation`,
  each limited to one user's own conversations.
- `app.domain.chat.AnswerGenerationError` — retrieval or generation failed; carries the `conversation_id`.
- `app.api.chat` — the router. It resolves every provider and repository through its factory.
- `app.api.deps.org_id_for(user)` — the tenant scope shared with the document endpoints: the user's `org_id`, or
  their own id if they have none.

### Sources from spreadsheets

Each entry of `sources` has a `table`. It is `null` unless the source is a spreadsheet:

```json
{"number": 1, "cited": true, "document_id": "...", "chunk_id": "...", "source": "orders.xlsx", "page": null,
 "score": 0.9, "table": {"sheet": "Orders 2024", "columns": ["Revenue"]}}
```

- `sheet` is `null` for a CSV file.
- `columns` are the columns the answer comes from, without those only used to filter rows. It can be empty, for example if
  rows were counted. See [Source columns](tabular-answer-modes.md#source-columns) for the exact rules.
- Answers stored before STORY-033A have `table: null`, even those from spreadsheets.
- A question that no spreadsheet result could be computed for has no spreadsheet in `sources`.

### Streaming

The streaming routes take the same request body and return `text/event-stream`. Each event is one `event:` line, one
`data:` line holding ASCII-only JSON, and a blank line:

```
event: conversation
data: {"conversation_id": "7f0c..."}

event: delta
data: {"text": "Revenue grew "}

event: delta
data: {"text": "12% [1]."}

event: done
data: {"conversation_id": "7f0c...", "message": {"id": "...", "role": "assistant", "content_markdown": "...", ...}}
```

- `conversation` always comes first, then any number of `delta`, then exactly one `done` or `error`. A stream that
  ends without either was cut off.
- `delta` is the model's raw Markdown. **`done` replaces it:** its message is the stored answer, with repaired
  Markdown, checked citations and the source list. The body is that of the non-streaming `201`.
- Answers from spreadsheets have no `delta`, because their numbers are checked first.
- `error` has the body of the non-streaming `502`. It covers every failure after the stream started, including
  retrieval and saving the answer. If the conversation was deleted meanwhile, retrying in it gives a `404`.
- `400`, `401`, `402`, `404`, `422`, `429` and `503` are decided before the stream starts and are ordinary JSON responses.
- **Disconnecting** stops the LLM call and stores no answer; the question is kept. A disconnect after the model has
  finished may come too late to prevent storing the complete answer.
- The routes are `POST`, so browsers must read them with `fetch`; `EventSource` can't send a body.

### Behaviour worth knowing

- **Privacy:** documents are shared within an org, conversations are not. Another user's conversation returns the
  same `404` as a missing one, in the same org too.
- **`sources`** lists every chunk the model was given. `number` is the `n` of the answer's `[n]` markers and `cited`
  says whether the answer uses it. Chunk text is not included. It is `null` for user messages.
- **`tokens_used`** is the total the LLM provider reported for the answer, `null` if it reported none. The question's
  embedding is not counted, nor are calls that classify the intent, that fail or that work out which columns of a spreadsheet are meant.
- **`latency_ms`** covers retrieval and generation, not the checks, building the providers or database writes.
- **Refused messages:** `400`, `402` if the [token quota](quota-enforcement.md) is used up, or `429` over the rate limit, with `{"detail", "code"}`: a sentence for the user and a
  stable name such as `prompt_injection`. Nothing is stored. See [the table](safety-pipeline.md#in-chat).
- **Masking:** personal data and secrets in a message are replaced before anything is stored or sent on, so the history
  can show `***MASKED***` where the user typed something else.
- **Errors:** `422` for a blank message, `503` if a provider has no API key or a check fails; neither stores anything. `502` if
  retrieval or generation fails: the question stays stored without an answer, and the body names the
  `conversation_id`. Retry there; the question then appears twice in the history.
- **No memory:** earlier messages are not given to the model, so "and the second one?" is not understood.
- The title is the first question, shortened to 80 characters.
- **Deleted documents** are not used for new answers, see
  [deleting a document](document-upload.md#deleting-a-document). Stored answers keep what they quoted.
- **Slow setup:** the OpenAI clients, also the one for moderation, are rebuilt for every message, before it is checked. On the development machine each took about
  0.7 s, blocking the server's event loop meanwhile.

## Config knobs

- `system_config.retrieval.top_k` (default `5`, env fallback `RETRIEVAL_TOP_K`) — chunks given to the model per
  question; at least 1.
- Those of the [safety pipeline](safety-pipeline.md#config-knobs).
- Those of the [LLM](llm-providers.md#config-knobs) and
  [embedding provider and vector store](embeddings-and-vectorstore.md#config-knobs).

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

Run from `backend/`. The last command needs Docker, and a system that doesn't block spaCy's native libraries:

```
pytest tests/unit/domain/chat tests/e2e/test_chat.py tests/e2e/test_chat_stream.py tests/e2e/test_chat_safety.py -q
pytest tests/integration/chat -q
```

- `tests/unit/domain/chat/test_service.py` — that only the checked text is stored and used, rejections, both turns stored, sources, title, follow-ups, each failure type,
  isolation by user and org.
- `tests/e2e/test_chat.py` — the HTTP API over in-memory fakes: response shapes, `top_k` from config, every error
  status, isolation.
- `tests/e2e/test_chat_safety.py` — every route with every outcome of the pipeline: masking, rejections, failing checks,
  each intent, and masking libraries that can't be loaded. The checks that need other systems are fakes, and so is masking.
- `tests/integration/chat/test_safety_pipeline.py` — STORY-044's six scenarios, with and without streaming, with the real
  masking and rate limiter; only moderation, the LLM and the embeddings are fakes.
- `tests/integration/chat/test_chat_flow.py` — upload → ask → answer → history over real Postgres, Redis and Qdrant,
  with fake embedding and LLM providers. It awaits the background task's body directly instead of using a Celery
  worker, which `tests/integration/documents/test_upload_processing.py` covers. Also asks again after the document is
  deleted.
- `tests/e2e/test_chat_stream.py` — the wire format, each failure as an `error` event or status, and that a
  disconnect closes the stream.
- `tests/integration/chat/test_spreadsheet_chat.py` — `table` in the response, the `done` event and the history, for
  spreadsheets, text documents and answers stored without it.
- `tests/integration/chat/test_chat_stream.py` — the same infrastructure behind a real `uvicorn` server: deltas
  arrive while the model is still generating, `done` equals the stored answer, and a disconnect stops the LLM.

## Story references

- STORY-023 — everything except streaming.
- STORY-033 — answers from spreadsheets.
- STORY-033A — `table` in `sources`.
- STORY-024A — the streaming routes, `AnswerStream`, `ChatService.stream_message`.
- STORY-044 — the safety pipeline and routing in all four message routes.
- STORY-056 — the `402` if the token quota is used up.
