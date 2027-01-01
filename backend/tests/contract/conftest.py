"""Real databases and local storage servers, from the fixtures of the integration tests."""

from __future__ import annotations

from tests.integration.db.mongo.conftest import (  # noqa: F401 (fixtures)
    mongo_client,
    mongo_connection,
    mongo_uri,
)
from tests.integration.db.postgres.conftest import (  # noqa: F401 (fixtures)
    _postgres_env,
    fresh_global_postgres_sessionmaker_cache,
    postgres_container,
    postgres_sessionmaker,
)
from tests.integration.storage.conftest import (  # noqa: F401 (fixtures)
    azure_client,
    azure_endpoint,
    gcs_client,
    gcs_credentials_file,
    gcs_endpoint,
    s3_admin,
    s3_client_provider,
    s3_endpoint,
    s3_env,
)
