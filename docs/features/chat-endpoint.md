# Chat endpoint

## Overview

Answers a question from the organization's documents and keeps the conversation: `POST /api/chat/message` runs
[retrieval](retrieval.md) and the [generation chain](generation-chain.md), and stores both turns through the
[conversation repository](conversation-repository.md). This is v1 of the chat part of plan §4.5/§7. The safety
pipeline and intent routing (STORY-044) and tabular answers (STORY-033) are not built yet.

## Interfaces / contracts

Every route needs a bearer token.

| Route | Result |
|---|---|
| `POST /api/chat/message` | `201`; starts a conversation and answers |
| `POST /api/chat/{conversation_id}/message` | `201`; answers in that conversation |
| `GET /api/conversations` | the caller's conversations, last active first, not paginated |
| `GET /api/conversations/{id}` | one conversation with its `messages`, oldest first |
| `DELETE /api/conversations/{id}` | `204`; also deletes the messages |

The request body is `{"message": "..."}`. The answer is `{"conversation_id", "message"}`, where `message` has the
same shape as in the history: `id`, `role`, `content_markdown`, `sources`, `tokens_used`, `latency_ms`, `created_at`.

- `app.domain.chat.ChatService(repository, chain, top_k)` — `send_message(org_id, user_id, question, conversation_id=None)`.
- `app.domain.chat.ConversationService(repository)` — `list_conversations`, `get_conversation`, `delete_conversation`,
  each limited to one user's own conversations.
- `app.domain.chat.AnswerGenerationError` — retrieval or generation failed; carries the `conversation_id`.
- `app.api.chat` — the router. It resolves every provider and repository through its factory.
- `app.api.deps.org_id_for(user)` — the tenant scope shared with the document endpoints: the user's `org_id`, or
  their own id if they have none.

### Behaviour worth knowing

- **Privacy:** documents are shared within an org, conversations are not. Another user's conversation returns the
  same `404` as a missing one, in the same org too.
- **`sources`** lists every chunk the model was given. `number` is the `n` of the answer's `[n]` markers and `cited`
  says whether the answer uses it. Chunk text is not included. It is `null` for user messages.
- **`tokens_used`** is the total the LLM provider reported for the answer, `null` if it reported none. The question's
  embedding is not counted, nor are calls that fail.
- **`latency_ms`** covers retrieval and generation, not building the providers or database writes.
- **Errors:** `422` for a blank message and `503` if a provider has no API key; neither stores anything. `502` if
  retrieval or generation fails: the question stays stored without an answer, and the body names the
  `conversation_id`. Retry there; the question then appears twice in the history.
- **No memory:** earlier messages are not given to the model, so "and the second one?" is not understood.
- **No limits:** message length and request rate are unchecked until STORY-036 and STORY-041.
- The title is the first question, shortened to 80 characters. Answers are not streamed.
- **Deleted documents** are not used for new answers, see
  [deleting a document](document-upload.md#deleting-a-document). Stored answers keep what they quoted.
- **Slow setup:** the OpenAI clients are rebuilt for every question. On the development machine each took about
  0.7 s, blocking the server's event loop meanwhile.

## Config knobs

- `system_config.retrieval.top_k` (default `5`, env fallback `RETRIEVAL_TOP_K`) — chunks given to the model per
  question; at least 1.
- Those of the [LLM](llm-providers.md#config-knobs) and
  [embedding provider and vector store](embeddings-and-vectorstore.md#config-knobs).

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

Run from `backend/`. Only the last command needs Docker:

```
pytest tests/unit/domain/chat tests/e2e/test_chat.py -q
pytest tests/integration/chat -q
```

- `tests/unit/domain/chat/test_service.py` — both turns stored, sources, title, follow-ups, each failure type,
  isolation by user and org.
- `tests/e2e/test_chat.py` — the HTTP API over in-memory fakes: response shapes, `top_k` from config, every error
  status, isolation.
- `tests/integration/chat/test_chat_flow.py` — upload → ask → answer → history over real Postgres, Redis and Qdrant,
  with fake embedding and LLM providers. It awaits the background task's body directly instead of using a Celery
  worker, which `tests/integration/documents/test_upload_processing.py` covers. Also asks again after the document is
  deleted.

## Story references

- STORY-023 — everything above.
