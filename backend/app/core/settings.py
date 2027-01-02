"""Bootstrap-level application settings (config precedence layers 2 & 3).

`Settings` is a `pydantic-settings` model that reads environment variables, falling
back to a `.env` file (via `python-dotenv`, if one exists on disk) and finally to
the field defaults declared below. That collapses the plan's "environment
variables -> `.env` defaults" precedence layers into a single object, since
`pydantic-settings` already applies env-var-overrides-dotenv-overrides-default
resolution internally.

This module never reads or writes a *real* `.env` file itself — it only declares
*how* one would be read if present, matching the shape documented in
`.env.example`. See `.claude/rules/config-management.md`.

`ConfigService` (`app/core/config.py`) is the only thing that combines this
bootstrap layer with layer 1 (the MongoDB `system_config` document). Feature code
should not import `Settings` to read a *runtime-tunable* value (active provider,
model name, limits) — it should go through `ConfigService.get(section)` instead.
`Settings` is appropriate for genuinely bootstrap-only concerns (DB connection
strings, the JWT signing key, ...).
"""

from functools import lru_cache

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Bootstrap settings sourced from environment variables / `.env`.

    Field names map to env vars of the same name (case-insensitive), matching
    `.env.example`. Every field here documents its purpose and default in
    `docs/reference/configuration.md`.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- App ---
    app_env: str = "local"
    app_secret_key: str = ""
    app_log_level: str = "INFO"

    # --- PostgreSQL ---
    postgres_host: str = "localhost"
    postgres_port: int = 5432
    postgres_db: str = "raas"
    postgres_user: str = "raas"
    postgres_password: str = ""

    # --- MongoDB (also hosts the system_config collection) ---
    mongo_uri: str = "mongodb://localhost:27017"
    mongo_db: str = "raas"

    # --- Redis ---
    redis_url: str = "redis://localhost:6379/0"

    # --- Worker (Celery, STORY-014) — bootstrap-only, see docs/reference/configuration.md ---
    worker_task_max_retries: int = 3
    worker_task_retry_backoff_seconds: int = 1
    worker_task_retry_backoff_max_seconds: int = 60
    worker_dead_letter_redis_key: str = "ragaas:dead_letter"

    # --- Qdrant ---
    qdrant_url: str = "http://localhost:6333"
    qdrant_api_key: str = ""

    # --- LLM / embedding provider credentials ---
    openai_api_key: SecretStr = SecretStr("")
    anthropic_api_key: SecretStr = SecretStr("")
    azure_openai_api_key: SecretStr = SecretStr("")
    azure_openai_endpoint: str = ""
    ollama_base_url: str = "http://localhost:11434"

    # --- Content moderation provider credentials ---
    openai_moderation_api_key: SecretStr = SecretStr("")

    # --- Payment provider credentials ---
    stripe_secret_key: SecretStr = SecretStr("")
    stripe_webhook_secret: SecretStr = SecretStr("")
    razorpay_key_id: str = ""
    razorpay_key_secret: SecretStr = SecretStr("")
    razorpay_webhook_secret: SecretStr = SecretStr("")
    paypal_client_id: str = ""
    paypal_client_secret: SecretStr = SecretStr("")
    # Id of the webhook at PayPal. Not a secret, but events are verified against it
    paypal_webhook_id: str = ""
    # Whether the credentials belong to PayPal's test environment, which has another address
    paypal_sandbox: bool = False
    # Page of the frontend to which the customer returns from the payment page (STORY-055)
    billing_return_url: str = "http://localhost:3000/billing"

    # --- Object storage credentials (empty AWS ones: boto3 looks for them itself, e.g. an IAM role)
    aws_access_key_id: SecretStr = SecretStr("")
    aws_secret_access_key: SecretStr = SecretStr("")
    aws_session_token: SecretStr = SecretStr("")
    # Path of a credentials file (empty: Google's library looks for credentials itself)
    google_application_credentials: str = ""
    azure_storage_connection_string: SecretStr = SecretStr("")

    # --- Auth ---
    jwt_algorithm: str = "HS256"
    jwt_access_token_expire_minutes: int = 15
    jwt_refresh_token_expire_days: int = 30

    # --- ConfigService fallback defaults for system_config sections ---
    # (layers 2/3 of the precedence chain; see docs/reference/configuration.md)
    db_active: str = "postgres"

    storage_active: str = "local"
    local_storage_base_path: str = "./var/storage"
    aws_s3_bucket: str = ""
    aws_region: str = ""
    gcs_bucket: str = ""
    azure_storage_container: str = ""

    llm_active: str = "openai"
    llm_model: str = "gpt-4o-mini"
    llm_temperature: float = 0.2
    llm_max_tokens: int = 1024
    llm_embedding_active: str = "openai"
    llm_embedding_model: str = "text-embedding-3-small"

    payment_active: str = "stripe"

    vectorstore_active: str = "qdrant"

    retrieval_top_k: int = 5

    safety_max_message_length: int = 4000
    safety_rate_limit_rpm: int = 60
    safety_org_rate_limit_rpm: int = 600
    safety_moderation_active: str = "openai"

    ingestion_max_upload_size_bytes: int = 20_971_520
    ingestion_allowed_extensions: str = ".txt,.pdf,.docx,.xlsx,.csv"
    ingestion_chunk_size: int = 1000
    ingestion_chunk_overlap: int = 200

    config_cache_ttl_seconds: int = 30


@lru_cache
def get_settings() -> Settings:
    """Return a process-wide cached `Settings` instance (Singleton-via-DI)."""
    return Settings()
