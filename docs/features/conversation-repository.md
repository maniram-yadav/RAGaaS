# Conversation/Message models + repository

## Overview

Stores chat history: conversations and the messages in them, including each answer's sources, intent,
latency and token usage. Implements the persistence half of plan §4.5 and the `Conversation`/`Message`
models of §6, following the repository pattern of
[document-model-repository.md](document-model-repository.md). The [chat endpoint](chat-endpoint.md) uses it.

## Interfaces / contracts

In `app.domain.chat`:

- `Conversation` — `id`, `org_id`, `user_id`, `title` (at most 255 characters in Postgres),
  `created_at`, `updated_at`. `updated_at` is the time of the last message.
- `Message` — `id`, `conversation_id`, `role`, `content_markdown`, `intent`, `sources_json`,
  `masked_entities_json`, `tokens_used`, `latency_ms`, `created_at`. The five fields from `intent` to
  `latency_ms` are nullable. `intent` and `masked_entities_json` are set on user messages, except on
  those stored before STORY-044. `sources_json=[]` ("no sources") is distinct from `None` ("not known").
- `MessageRole` — `USER`, `ASSISTANT`; a `str` enum, stored as text.
- `ConversationHistory` — a `Conversation` and its `messages`, oldest first.
- `IConversationRepository`:
  - `create_conversation(conversation)`
  - `add_message(org_id, message)` — also sets the conversation's `updated_at`.
  - `get_conversation(org_id, conversation_id)` — a `ConversationHistory`, or `None`.
  - `list_conversations(org_id, user_id)` — last active first, without messages, not paginated.
  - `tokens_used_since(org_id, since)` — the sum over the messages of all users, for [quotas](quota-enforcement.md).
  - `delete_conversation(org_id, conversation_id)` — also deletes the messages.
- `ConversationNotFoundError` — raised by `add_message` and `delete_conversation`.

Rules every implementation must keep:

- **Tenant isolation:** another org's conversation behaves exactly like a missing one.
- **Not isolated by user:** apart from `list_conversations`, methods check the org only. A caller that
  must keep a conversation private to its owner has to compare `Conversation.user_id` itself, as
  `ConversationService` does.
- **The store assigns timestamps.** Those set on an entity passed in are ignored, so that messages
  written by different servers are ordered by one clock.

In `app.infrastructure.db.postgres`: `PostgresConversationRepository`, `ConversationModel`,
`MessageModel`, and Alembic migration `0004_create_conversations_and_messages` (after `0003`).
`messages.conversation_id` cascades on delete. `conversations.user_id` does not, so a user who has
conversations can't be deleted. It is resolved with
`RepositoryFactory.get_conversation_repository()`; another backend registers itself with
`register_conversation_repository(name)`.

## Config knobs

None added. It uses the `POSTGRES_*` variables like the other Postgres repositories; see
[docs/reference/configuration.md](../reference/configuration.md).

## Testing

From `backend/`:

- `pytest tests/unit/domain/chat -q` — entity fields and defaults, interface shape, error.
- `pytest tests/integration/db/postgres/test_conversation_repository.py -q` (needs Docker) —
  chronological order, round trip of every field, SQL `NULL` for unpopulated fields, `updated_at`,
  listing order, cascade delete, and isolation between orgs for reads, writes and deletes.
- `pytest tests/integration/db/postgres/test_conversation_migration.py -q` (needs Docker) — the
  migrated tables match the ORM models; downgrade and re-upgrade work.

## Story references

- STORY-022 — everything above, except:
- STORY-023 — registration with `RepositoryFactory`.
- STORY-045 — the MongoDB implementation and the contract tests of both, see [mongodb-backend.md](mongodb-backend.md).
- STORY-056 — `IConversationRepository.tokens_used_since`.
