# Contract tests

## Overview

One suite of tests per interface, run against every implementation of it, so that a database, storage, LLM or payment
provider can be replaced by another without surprises (Liskov substitution, plan §10). A discovery check finds every
implementation in `backend/app` and fails for those without contract tests. Both run in CI on every pull request.

## Interfaces / contracts

All in `backend/tests/contract/`:

- `framework.Contract` — the base class of every suite. A suite names its `interface`. A subclass whose name begins with
  `Test` names the `implementation`, which registers it. An inherited test checks that the suite really runs against it.
- `discovery.py` — imports all of `app` (except Alembic's migrations) and compares the implementations found with the
  registered ones.
- `exemptions.py` — what runs without contract tests, each with a reason.
- `test_registration.py` — the check itself, and tests that it fails when it should.

| Interface | Implementations tested | File |
|---|---|---|
| The nine repositories and `ITabularStore` | Postgres, MongoDB | `test_*_repository.py`, `test_tabular_store.py` |
| `IStorageService` | local, S3, GCS, Azure | `test_storage_service.py` |
| `ILLMProvider` | OpenAI, Azure OpenAI, Anthropic, Ollama, `MeteredLLMProvider` | `test_llm_provider.py` |
| `IPaymentProvider` | Stripe, Razorpay, PayPal | `test_payment_provider.py` |
| `IEmbeddingProvider` | OpenAI | `test_embedding_provider.py` |
| `IModerationProvider` | OpenAI | `test_moderation_provider.py` |
| `IVectorStore` | Qdrant | `test_vector_store.py` |
| `ITokenUsage`, `IUploadLock` | Redis | `test_quotas.py` |
| `IRateLimiter` | Redis | `test_rate_limiter.py` |
| `IRetriever` | semantic, tabular, tabular first | `test_retriever.py` |
| `BaseLoader` | text, PDF, DOCX, Excel, CSV | `test_loader.py` |

### Adding an implementation

Add a subclass to the suite of its interface, with the fixtures the suite asks for:

```python
class TestSqliteUserRepository(OnSqlite, UserRepositoryContract):
    implementation = SqliteUserRepository
```

Until then, `test_registration.py` fails and names the class. A new interface needs a suite as soon as it has an
implementation, or an entry in `exemptions.py`.

### Exempt

Exempting an interface also exempts its future implementations.

- `PipelineHandler`, `IntentHandler`, `IntentClassifier`, `InjectionDetector`, `ColumnSelectionStrategy`,
  `TabularAnswerer` — their implementations do different things and don't replace each other.
- `BaseProcessingPipeline` — a template method; the common part is the base class, which has its own tests.
- `_TokenBlacklistPort`, `SystemConfigCollection` — Protocols, whose implementations can't be found.
- `OpenAICompatibleProvider` — only the base class of two providers that are tested.

### Limits

- Classes defined inside a function are not found.
- The check sees that an implementation is registered, not that none of its tests are skipped. In CI,
  `--require-services` does ([integration-tests.md](integration-tests.md)).
- LLM, payment, embedding and moderation providers run against fakes of the vendors' APIs, not the real ones.
- `IRetriever` documents errors for a failing embedding or vector store. The suite doesn't test them, because
  `TabularRetriever` can often answer without either.

## Config knobs

None.

## Testing

From `backend/`. Docker is needed for everything that uses a database, Redis, Qdrant or a storage server:

```
pytest tests/contract -q
pytest tests/contract/test_registration.py -q   # only the check; no Docker
```

In CI, the job `Contract tests` of `.github/workflows/backend-ci.yml` runs all of them. To block merging, it must be a
required status check in the branch protection of `main`.

What is particular to one implementation stays in `tests/unit/` and `tests/integration/`.

## Story references

- STORY-059 — the framework, the discovery check, the CI job, and the suites that were missing.
- STORY-060 — `--require-services` in the CI job.
- STORY-045, STORY-046, STORY-047, STORY-048, STORY-057 and the billing stories — the suites it builds on.
