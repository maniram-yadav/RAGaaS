# Integration tests

## Overview

The tests in `backend/tests/integration/` run repositories, workers and whole API flows against real Postgres, MongoDB,
Redis and Qdrant, which the tests start themselves with `testcontainers` (plan §10). The CI job `Integration tests` runs
all of them on every pull request, and fails if a test was skipped or if one of the four services was never started.

## Interfaces / contracts

No change in `app/`. In `backend/tests/`:

- `services.py` — the only place that starts the four services: `postgres_server()`, `mongo_server()`,
  `redis_server()`, `qdrant_server()`. `IMAGES` must be the images of `docker-compose.yml`; a test compares them. Each
  service reports its own version once it answers. There is no fallback: without Docker, the tests fail.
- `require_services.py` — the pytest option `--require-services`. A run that would pass fails if a test was skipped,
  deselected or expected to fail (`xfail`), or if one of the four was not started. It also lists what was started.
- `.github/workflows/backend-ci.yml` — the job `integration-tests`. The job `contract-tests` uses the option too, as
  most tests of the repositories are there ([contract-tests.md](contract-tests.md)).

`mongo_server()` waits until MongoDB accepts a login. `testcontainers` itself returns about 6 seconds too early, as it
mistakes the temporary server that creates the user for the real one.

New tests take the fixtures of the `conftest.py` files, or start a service with `services.py`.

### Limits

- The option sees that a service was started, not which tests use it.
- S3, GCS and Azure run as local emulators, and OpenAI and the other vendors as fakes.

## Config knobs

None. The fixtures point the existing variables (`POSTGRES_*`, `MONGO_URI`, `REDIS_URL`, `QDRANT_URL`, ...) at the
containers; see [docs/reference/configuration.md](../reference/configuration.md).

## Testing

From `backend/`, with Docker running:

```
pytest tests/integration --require-services   # as in CI
pytest tests/integration/billing              # a part; leave out the option, which wants all four services
pytest tests/unit/test_require_services.py    # the option itself; no Docker
```

To block merging, `Integration tests` must be a required status check in the branch protection of `main`. Until then the
job `Lint, type-check, test` runs these tests too.

## Story references

- STORY-060 — the CI job, `services.py` and `--require-services`.
- STORY-004 and later — the tests themselves, described in the docs of their features.
