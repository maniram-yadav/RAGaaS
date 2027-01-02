# Quota enforcement

## Overview

Refuses uploads and chat messages that an organization's plan doesn't allow, before they cost anything. Implements the
enforcement of plan quotas at the gateway from plan §4.8 and §15, and the usage metering it needs. Uses the
[plans](billing-plans.md) and [subscriptions](subscriptions-and-invoices.md).

| Quota in `Plan.quotas_json` | Enforced at | What counts |
|---|---|---|
| `max_docs` | `POST /api/documents/upload` | Every stored document that the list shows, also failed ones |
| `max_tokens_per_month` | All four chat routes, streaming or not | The tokens of all LLM calls of chat, per calendar month in UTC |
| `max_seats` | **Nowhere** | There is no way to add a member to an organization yet |

## Interfaces / contracts

### What the client gets

- **402** with `{"detail", "code": "quota_exceeded"}` if a quota is used up. `detail` is for the user, for example "The
  document limit of your Free plan (10) is reached. Upgrade your plan, or delete documents you no longer need." For tokens
  it has the date on which they start again. Nothing is stored.
- **503** if the quota can't be checked. Nothing is let through then.

### Which limit applies

- The plan of the organization's running subscription: `trialing`, `active` or `past_due`, as the provider is still trying
  to collect the last. `pending`, `suspended` and `canceled` ones don't count. A plan that was cancelled stays `active` until
  the end of the paid period.
- **Several running subscriptions:** the highest limit of each quota.
- **No running subscription:** the free plan, which is the stored one with the price 0.
- **Plans, but no free one:** refused with "Choose a plan to continue".
- **No plans stored at all:** nothing is limited, and each check logs a warning. Billing isn't set up then, and nobody
  could upgrade. **So a deployment that wants quotas must [seed the plans](billing-plans.md#seeding)**, also in the other
  database before switching `db.active`.
- A quota that a plan doesn't name is unlimited.
- A user without an organization is an organization of their own (`org_id_for`).
- After a change to a smaller plan, existing documents stay, but no more can be uploaded until there is room.

### Classes

Exported from `app.domain.billing`:

- `QuotaService` (`app/domain/billing/quotas.py`) — `check_documents(org_id)`, `document_slot(org_id)` (a context manager in
  which the document is created), `check_tokens(org_id)` and `add_tokens(org_id, tokens)`. The checks raise
  `QuotaExceededError`, whose message is for the user, or `QuotaCheckError`.
- `ITokenUsage` and `IUploadLock` (same file) — implemented by `RedisTokenUsage` and `RedisUploadLock`
  (`app/infrastructure/quota/redis_quota.py`) with the Redis client that the rate limiter uses too.
- `TokenQuotaHandler` (`app/domain/billing/metering.py`) — a handler of the [safety pipeline](safety-pipeline.md), after
  the rate limit and before the first use of the LLM.
- `MeteredLLMProvider` (same file) — wraps the `ILLMProvider` of a chat request and counts every call.

`app/api/quotas.py` has `get_quota_service` and the two responses. Added for this to existing interfaces:
`IDocumentRepository.count_by_org` and `IConversationRepository.tokens_used_since`.

### Documents

The documents in the database are counted, so there is no count that could get lost or be wrong. An upload is checked before
its file is stored. It is checked again when the document is created, under a lock in Redis per organization, so
simultaneous uploads can't exceed the limit. One that loses this race gets the 402, and its file is deleted. The lock expires after
30 s, so the limit could only be exceeded if the database took longer than that.

### Tokens

- **All LLM calls of chat count:** classifying the intent, choosing columns, reading conditions, and the answer. So
  more is counted than the `tokens_used` of the answers. Embeddings, moderation, and the descriptions of columns that
  the worker generates after an upload are not counted.
- **Estimates:** if the provider reports no tokens, one per 4 bytes of prompt and answer is counted. This includes calls
  that are stopped early, by a disconnect or a timeout. Otherwise hanging up before the end would be free.
- **The limit can be exceeded a little.** What a message costs is only known afterwards, so one that starts below the
  limit is answered. That goes for all messages running at that moment; the [rate limit](safety-pipeline.md#rate-limiting) bounds
  how many those are.
- **Calendar month, not billing period:** the quota is per month, while a plan can be paid per year, and the free plan has
  no period.

The count is in Redis, in `billing:tokens:{<org_id>}:<YYYY-MM>`, for 40 days. **If it is lost,** the next message restores it
from the `tokens_used` of the answers stored this month. That is less than before: the helper calls and the answers in deleted
conversations are missing. Deleting a conversation otherwise gives no tokens back.

**If Redis is unavailable,** requests are refused, as with the rate limit; authentication needs Redis anyway. If it fails
only after the answer, the user gets the answer, and the log says how many tokens were not counted.

## Config knobs

None added. The limits are in the stored plans. `REDIS_URL` is where the counts and locks are, and `system_config.db.active` decides
which database's plans, subscriptions and documents apply. See
[docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

From `backend/`; the last three need Docker:

- `pytest tests/unit/domain/billing -q` — which limit applies, months, restoring a count, and counting LLM calls.
- `pytest tests/integration/billing/test_quotas.py -q` — real requests on Postgres and MongoDB with a real Redis: both quotas
  used up, simultaneous uploads, a subscription that starts and ends, a lost count, and Redis unavailable. The LLM,
  embeddings, vector store, moderation and PII masking are fakes.
- `pytest tests/integration/billing/test_redis_quota.py tests/contract/test_quotas.py -q` — the count and the lock.
- `pytest tests/integration/chat/test_chat_stream.py -q` — also that an answer cut off by a real disconnect is counted.

The two repository methods are in the [contract tests](mongodb-backend.md).

## Story references

- STORY-056 — everything above.
