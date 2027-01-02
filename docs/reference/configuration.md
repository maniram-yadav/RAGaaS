# Configuration reference

RAGaaS resolves every runtime setting through one precedence chain (plan §4.9/§11), implemented by
`ConfigService` (STORY-003):

1. **`system_config` collection in MongoDB** — single source of truth for runtime-tunable settings
   (which provider is active, model params, limits). Can change without a redeploy.
2. **Environment variables** — bootstrap/infra-level settings (connection strings, secrets).
3. **`.env` defaults** — local-dev fallback for the above.

Two files document the *shape* of this configuration without holding any real values:
`config/system_config.example.json` (layer 1) and `.env.example` (layers 2/3). **Neither file is loaded
by the application at runtime** — they exist so a human or agent can see every configurable key in one
place. The real `.env` (git-ignored, never read/edited by an agent — see
[.claude/rules/config-management.md](../../.claude/rules/config-management.md)) and the real Mongo
`system_config` document are what the app actually reads.

To add a new key, use the `add-config-key` skill (or `/add-config-key`) — it keeps this doc and both
template files in sync in one pass.

## `system_config` sections (`config/system_config.example.json`)

| Section | Key | Purpose | Default |
|---|---|---|---|
| `db` | `active` | Which `IDatabase`/repository backend is active | `postgres` (`postgres` \| `mongo`) |
| `storage` | `active` | Which `IStorageService` backend is active | `local` (`local` \| `s3` \| `gcs` \| `azure`) |
| `storage` | `local.base_path` | Local filesystem storage root | `./var/storage` |
| `storage` | `s3.bucket`, `s3.region` | S3 target (STORY-046). The bucket must exist; the region must be the bucket's. Both are required when `storage.active` is `s3` | empty |
| `storage` | `gcs.bucket` | GCS target (STORY-047). The bucket must exist. Required when `storage.active` is `gcs` | empty |
| `storage` | `azure.container` | Azure Blob target (STORY-047). The container must exist. Required when `storage.active` is `azure` | empty |
| `llm` | `active` | Which `ILLMProvider` is active | `openai` (`openai` \| `anthropic` \| `azure_openai` \| `ollama`) |
| `llm` | `model` | Model name passed to the active provider, so change it together with `llm.active`. For `azure_openai` it is the *deployment* name; for `ollama`, a model already pulled on the server. See [LLM providers](../features/llm-providers.md) for models that don't work yet | `gpt-4o-mini` |
| `llm` | `temperature` | Generation temperature. Anthropic accepts 0 to 1, and it is ignored for Claude models that have no temperature (4.7 and later) | `0.2` |
| `llm` | `max_tokens` | Generation max tokens. Claude models that think spend part of it on thinking | `1024` |
| `llm` | `embedding_active` | Which `IEmbeddingProvider` is active, independent of `llm.active` (STORY-016). Changing it, or `embedding_model`, makes already stored vectors incompatible: documents must be re-embedded | `openai` (only option so far) |
| `llm` | `embedding_model` | Model name for `IEmbeddingProvider` | `text-embedding-3-small` |
| `payment` | `active` | Which `IPaymentProvider` is active | `stripe` (`stripe` \| `razorpay` \| `paypal`). They differ in what they can do, see [Payment providers](../features/payment-providers.md#differences-between-the-providers) |
| `vectorstore` | `active` | Which `IVectorStore` is active | `qdrant` |
| `retrieval` | `top_k` | How many chunks are retrieved and put in the prompt for each chat question; must be at least 1 (STORY-023) | `5` |
| `safety` | `max_message_length` | Max characters in a chat message, not counting whitespace around it; must be at least 1 (STORY-036) | `4000` |
| `safety` | `rate_limit.requests_per_minute` | Chat messages per minute for each user, as a token bucket: also the size of a burst; must be at least 1 (STORY-041) | `60` |
| `safety` | `rate_limit.org_requests_per_minute` | The same for all users of an organization together (STORY-041) | `600` |
| `safety` | `moderation.active` | Which `IModerationProvider` is active | `openai` |
| `ingestion` | `max_upload_size_bytes` | Max accepted size for `POST /api/documents/upload` (STORY-010) | `20971520` (20 MiB) |
| `ingestion` | `allowed_extensions` | Allow-listed file extensions the upload endpoint accepts (STORY-010) | `[".txt", ".pdf", ".docx", ".xlsx", ".csv"]` |
| `ingestion` | `chunking.chunk_size` | Max characters per text chunk, for every file type without an override (STORY-015) | `1000` |
| `ingestion` | `chunking.chunk_overlap` | Max characters repeated between neighbouring chunks; must be smaller than the chunk size (STORY-015) | `200` |
| `ingestion` | `chunking.by_file_type.<ext>.chunk_size`/`.chunk_overlap` | Per-file-type override of either value. `<ext>` has **no leading dot** (`pdf`, not `.pdf`), because dots are path separators in MongoDB; omitted values inherit the two defaults above (STORY-015) | `{}` (no overrides) |
| — | `config_cache_ttl_seconds` | `ConfigService` in-process cache TTL | `30` |

Credentials/secrets are **never** stored here, even for an "active" provider — see below.

## Env vars (`.env.example`)

| Var | Purpose |
|---|---|
| `APP_ENV`, `APP_SECRET_KEY`, `APP_LOG_LEVEL` | App bootstrap + JWT signing key |
| `DB_ACTIVE`, `STORAGE_ACTIVE`, `LLM_ACTIVE`, `PAYMENT_ACTIVE`, `VECTORSTORE_ACTIVE`, `SAFETY_MODERATION_ACTIVE` | `ConfigService` layer-2/3 fallback for the matching `system_config` `*.active` key when the Mongo document has no value for that section (STORY-003) |
| `LLM_MODEL`, `LLM_TEMPERATURE`, `LLM_MAX_TOKENS`, `LLM_EMBEDDING_ACTIVE`, `LLM_EMBEDDING_MODEL` | `ConfigService` fallback for `llm.*` tunables |
| `RETRIEVAL_TOP_K` | `ConfigService` fallback for `retrieval.top_k` (STORY-023) |
| `SAFETY_MAX_MESSAGE_LENGTH` | `ConfigService` fallback for `safety.max_message_length` (STORY-036) |
| `SAFETY_RATE_LIMIT_RPM` | `ConfigService` fallback for `safety.rate_limit.requests_per_minute` |
| `SAFETY_ORG_RATE_LIMIT_RPM` | `ConfigService` fallback for `safety.rate_limit.org_requests_per_minute` (STORY-041) |
| `INGESTION_MAX_UPLOAD_SIZE_BYTES`, `INGESTION_ALLOWED_EXTENSIONS` | `ConfigService` fallback for `ingestion.max_upload_size_bytes`/`ingestion.allowed_extensions` (STORY-010) |
| `INGESTION_CHUNK_SIZE`, `INGESTION_CHUNK_OVERLAP` | `ConfigService` fallback for `ingestion.chunking.chunk_size`/`chunk_overlap` (STORY-015); per-file-type overrides are `system_config`-only |
| `CONFIG_CACHE_TTL_SECONDS` | `ConfigService` in-process cache TTL (seconds) — also documented as `system_config.config_cache_ttl_seconds`'s default |
| `POSTGRES_HOST/PORT/DB/USER/PASSWORD` | Postgres connection (SQLAlchemy async) |
| `MONGO_URI`, `MONGO_DB` | Mongo connection (Motor) — also where `system_config` itself lives |
| `REDIS_URL` | Celery broker/result backend (STORY-014), rate limiting, token blacklist |
| `WORKER_TASK_MAX_RETRIES`, `WORKER_TASK_RETRY_BACKOFF_SECONDS`, `WORKER_TASK_RETRY_BACKOFF_MAX_SECONDS` | Celery retry/backoff policy read once at worker startup (STORY-014) — bootstrap-only, see note below |
| `WORKER_DEAD_LETTER_REDIS_KEY` | Redis list key tasks are pushed to once retries are exhausted (dead-letter pattern, STORY-014) |
| `QDRANT_URL`, `QDRANT_API_KEY` | Default vector store |
| `JWT_ALGORITHM` | python-jose signing algorithm (STORY-006), paired with `APP_SECRET_KEY` |
| `JWT_ACCESS_TOKEN_EXPIRE_MINUTES`, `JWT_REFRESH_TOKEN_EXPIRE_DAYS` | Token lifetimes |
| `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `AZURE_OPENAI_API_KEY`/`_ENDPOINT`, `OLLAMA_BASE_URL` | LLM/embedding provider credentials. Only those of the active providers are needed. `AZURE_OPENAI_ENDPOINT` is the resource's URL; `OLLAMA_BASE_URL` defaults to `http://localhost:11434` (STORY-048) |
| `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY` | S3 credentials (STORY-046). If both are empty, boto3 looks for credentials itself, e.g. an IAM role |
| `AWS_SESSION_TOKEN` | Only needed with temporary S3 credentials (STORY-046). Default empty |
| `AWS_S3_BUCKET`, `AWS_REGION` | `ConfigService` fallback for `storage.s3.bucket`/`storage.s3.region` |
| `GOOGLE_APPLICATION_CREDENTIALS` | Path of a Google credentials file for GCS (STORY-047). If empty, Google's library looks for credentials itself, e.g. an attached service account |
| `AZURE_STORAGE_CONNECTION_STRING` | Azure Blob credentials (STORY-047). Must contain an `AccountKey`, which signs the presigned URLs |
| `LOCAL_STORAGE_BASE_PATH`, `GCS_BUCKET`, `AZURE_STORAGE_CONTAINER` | `ConfigService` fallback for `storage.local.base_path`/`storage.gcs.bucket`/`storage.azure.container` |
| `STRIPE_SECRET_KEY`, `STRIPE_WEBHOOK_SECRET` | Stripe API key and the signing secret of its webhook endpoint (STORY-053). Both are required to use Stripe |
| `BILLING_RETURN_URL` | Page of the frontend to which the payment page sends the customer back, with `checkout=success` or `checkout=canceled` added to its query (STORY-055). Default `http://localhost:3000/billing` |
| `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET`, `RAZORPAY_WEBHOOK_SECRET` | Razorpay API key, and the secret entered for its webhook (STORY-057). All are required to use Razorpay |
| `PAYPAL_CLIENT_ID`, `PAYPAL_CLIENT_SECRET`, `PAYPAL_WEBHOOK_ID` | Credentials of the REST app at PayPal, and the id PayPal gave the webhook (STORY-057). All are required to use PayPal |
| `PAYPAL_SANDBOX` | Whether these belong to PayPal's test environment, which has another address (STORY-057). Default `false` |
| `OPENAI_MODERATION_API_KEY` | Moderation provider credential. Required for chat: without it every message gets a 503 (STORY-044) |
| `NEXT_PUBLIC_API_BASE_URL` | Frontend → backend API base URL |
| `NEXT_PUBLIC_SITE_URL` | Canonical frontend origin used to build absolute URLs in `frontend/app/sitemap.ts`/`robots.ts` (STORY-007) |

## Worker (Celery) config — a deliberate exception to the usual layering

`app/workers/celery_app.py` reads `WORKER_TASK_MAX_RETRIES`/`WORKER_TASK_RETRY_BACKOFF_SECONDS`/
`WORKER_TASK_RETRY_BACKOFF_MAX_SECONDS`/`WORKER_DEAD_LETTER_REDIS_KEY` from `Settings` **only** —
not layered through `system_config`/`ConfigService`, unlike most other tunables in this doc. This is a
deliberate simplification: `ConfigService.get()` is a coroutine (Motor-backed), while these values are
needed synchronously, when tasks are declared at worker process import time. They are read once there,
exactly like a connection string. (Task *bodies* can read `ConfigService`: since STORY-015 they run async
code through `app.workers.async_bridge.run_async`.) Revisit this if/when a story needs the retry policy to change
without a worker restart.

## Why the split

`system_config` holds *which strategy is active and its non-secret tunables* — it's meant to be changed
at runtime by an admin (STORY-050) without touching infrastructure. Env vars hold *how to physically
connect* to something, including anything secret — those require a redeploy/restart and must never be
written to Mongo in plaintext (plan §11).
