"""Unit tests for what the admin config API accepts as `system_config`."""

from __future__ import annotations

import copy
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from app.core import llm_provider_factory
from app.core.config import SECTION_DEFAULT_BUILDERS, ConfigService
from app.core.config_schema import SECTION_SCHEMAS, check_section, known_settings
from app.core.settings import Settings, get_settings

EXAMPLE = Path(__file__).resolve().parents[4] / "config" / "system_config.example.json"
MISSING = object()


@pytest.fixture(autouse=True)
def _environment(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """No credentials but those a test sets."""
    for name in (
        "OPENAI_API_KEY",
        "ANTHROPIC_API_KEY",
        "AZURE_OPENAI_API_KEY",
        "AZURE_OPENAI_ENDPOINT",
        "AZURE_STORAGE_CONNECTION_STRING",
        "AWS_S3_BUCKET",
        "AWS_REGION",
        "STRIPE_SECRET_KEY",
        "STRIPE_WEBHOOK_SECRET",
        "RAZORPAY_KEY_ID",
        "PAYPAL_CLIENT_ID",
    ):
        monkeypatch.setenv(name, "")
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def _default(section: str) -> dict[str, Any]:
    return ConfigService(None, Settings(_env_file=None)).default_section(section)


def _check(path: str, value: object) -> list[tuple[str, str]]:
    """The problems after setting (or removing) `path` in the default section."""
    section, *parents, key = path.split("/")
    previous = _default(section)
    values = copy.deepcopy(previous)
    target = values
    for parent in parents:
        target = target.setdefault(parent, {})
    if value is MISSING:
        del target[key]
    else:
        target[key] = value
    problems = check_section(section, values, previous)
    return [("/".join(problem.path), problem.message) for problem in problems]


def test_every_section_has_a_schema() -> None:
    assert SECTION_SCHEMAS.keys() == SECTION_DEFAULT_BUILDERS.keys()


@pytest.mark.parametrize("section", sorted(SECTION_SCHEMAS))
def test_the_defaults_and_the_documented_example_are_valid(section: str) -> None:
    default = _default(section)
    example = known_settings(section, json.loads(EXAMPLE.read_text("utf-8"))[section])

    assert check_section(section, default, default) == []
    assert check_section(section, example, example) == []
    assert example == default


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("db/active", "mongo"),
        ("storage/local/base_path", "/data"),
        ("llm/temperature", 1),
        ("retrieval/top_k", 1),
        ("safety/rate_limit/requests_per_minute", 10),
        ("ingestion/allowed_extensions", [".PDF"]),
        ("ingestion/chunking/by_file_type/pdf", {"chunk_size": 300}),
        ("ingestion/chunking/chunk_overlap", 0),
    ],
)
def test_valid_changes(path: str, value: object) -> None:
    assert _check(path, value) == []


@pytest.mark.parametrize(
    ("path", "available"),
    [
        ("db/active", "mongo, postgres"),
        ("storage/active", "azure, gcs, local, s3"),
        ("llm/active", "anthropic, azure_openai, ollama, openai"),
        ("llm/embedding_active", "openai"),
        ("vectorstore/active", "qdrant"),
        ("safety/moderation/active", "openai"),
        ("payment/active", "paypal, razorpay, stripe"),
    ],
)
def test_an_unknown_provider_is_refused_and_the_known_ones_are_named(
    path: str, available: str
) -> None:
    assert _check(path, "nope") == [(path, f"Unknown provider. Available: {available}")]


def test_a_newly_registered_provider_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(llm_provider_factory.LLM_PROVIDER_REGISTRY, "new", lambda section: None)  # type: ignore[arg-type,return-value]

    assert _check("llm/active", "new") == []


@pytest.mark.parametrize(
    "path",
    [
        "db/active",
        "storage/active",
        "storage/s3/region",
        "llm/model",
        "retrieval/top_k",
        "safety/rate_limit/org_requests_per_minute",
        "ingestion/chunking/by_file_type",
    ],
)
def test_a_missing_setting_is_refused(path: str) -> None:
    assert _check(path, MISSING) == [(path, "Field required")]


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("storage/s3", "files"),
        ("storage/local/base_path", ""),
        ("storage/gcs/bucket", "a\nb"),
        ("storage/gcs/bucket", " files"),
        ("llm/model", 3),
        ("llm/model", "m" * 1025),
        ("llm/temperature", 2.1),
        ("llm/temperature", "0.2"),
        ("llm/temperature", True),
        ("llm/temperature", float("nan")),
        ("llm/max_tokens", 0),
        ("llm/max_tokens", 2**63),
        ("llm/max_tokens", 1.5),
        ("retrieval/top_k", "5"),
        ("retrieval/top_k", True),
        ("safety/max_message_length", -1),
        ("ingestion/allowed_extensions", []),
        ("ingestion/allowed_extensions", ".pdf"),
        ("ingestion/allowed_extensions", "x"),
    ],
)
def test_a_value_of_the_wrong_type_or_range_is_refused(path: str, value: object) -> None:
    ((where, _),) = _check(path, value)
    assert where == path


def test_unsupported_file_types_are_refused() -> None:
    ((where, message),) = _check("ingestion/allowed_extensions", [".pdf", ".exe"])
    assert where == "ingestion/allowed_extensions/1"
    assert "Unsupported file type" in message
    for file_type in (".pdf", "PDF", "exe"):
        ((where, _),) = _check(f"ingestion/chunking/by_file_type/{file_type}", {"chunk_size": 300})
        assert where.startswith("ingestion/chunking/by_file_type")


def test_an_overlap_as_large_as_the_chunk_is_refused() -> None:
    ((where, message),) = _check("ingestion/chunking/chunk_overlap", 1000)
    assert where == "ingestion/chunking"
    assert "chunk_overlap < chunk_size" in message

    ((where, _),) = _check("ingestion/chunking/by_file_type/pdf", {"chunk_size": 100})
    assert where == "ingestion/chunking"


def test_all_problems_are_reported_together() -> None:
    previous = _default("llm")
    problems = check_section("llm", {**previous, "active": "nope", "max_tokens": 0}, previous)
    assert [problem.path for problem in problems] == [("llm", "active"), ("llm", "max_tokens")]


@pytest.mark.parametrize("backend", ["s3", "gcs", "azure"])
def test_a_storage_backend_without_its_target_is_refused(backend: str) -> None:
    ((where, message),) = _check("storage/active", backend)
    assert where == "storage/active"
    assert f"storage.{backend}" in message


def test_the_target_of_the_active_storage_cannot_be_removed() -> None:
    previous = {**_default("storage"), "active": "s3", "s3": {"bucket": "b", "region": "r"}}
    without_bucket = {**previous, "s3": {"bucket": "", "region": "r"}}

    assert check_section("storage", previous, _default("storage")) == []
    ((problem),) = check_section("storage", without_bucket, previous)
    assert problem.path == ("storage", "active")


def test_a_provider_without_its_credential_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    assert _check("llm/active", "anthropic") == [
        ("llm/active", "Can't be used: ANTHROPIC_API_KEY is not set")
    ]

    monkeypatch.setenv("ANTHROPIC_API_KEY", "key")
    get_settings.cache_clear()
    assert _check("llm/active", "anthropic") == []


def test_a_payment_provider_needs_both_of_its_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    def check() -> list[str]:
        problems = check_section("payment", {"active": "stripe"}, {"active": "other"})
        return [problem.message for problem in problems]

    assert check() == ["Can't be used: STRIPE_SECRET_KEY is not set"]

    monkeypatch.setenv("STRIPE_SECRET_KEY", "key")
    get_settings.cache_clear()
    assert check() == ["Can't be used: STRIPE_WEBHOOK_SECRET is not set"]

    monkeypatch.setenv("STRIPE_WEBHOOK_SECRET", "secret")
    get_settings.cache_clear()
    assert check() == []


def test_other_settings_can_change_while_the_credential_is_missing() -> None:
    assert _check("llm/max_tokens", 10) == []


SECRETS = [
    "sk-proj-abcdefghijklmnop1234",
    "sk-ant-api03-abcdefghijklmnop",
    "sk_live_abcdefghijklmnop1234",
    "whsec_abcdef",
    "AKIAIOSFODNN7EXAMPLE",
    "AIza" + "x" * 35,
    "DefaultEndpointsProtocol=https;AccountKey=abc==",
    "-----BEGIN PRIVATE KEY-----",
    "eyJhbGciOi.eyJzdWIiOi.c2ln",
    "mongodb://user:password@host/db",
]


@pytest.mark.parametrize("secret", SECRETS)
def test_credentials_are_refused_and_never_repeated(secret: str) -> None:
    ((where, message),) = _check("llm/model", secret)
    assert where == "llm/model"
    assert "credential" in message
    for path in ("llm/api_key", "storage/s3/secret_access_key", "llm/active"):
        ((where, message),) = _check(path, secret)
        assert where == path
        assert secret not in message


@pytest.mark.parametrize(
    "model",
    [
        "claude-sonnet-4-5-20250929",
        "llama3.2:3b-instruct-q4_K_M",
        "ft:gpt-4o-mini-2024-07-18:my-org:custom-suffix:9abcdefg",
        "hf.co/org/Task-sk-model",
    ],
)
def test_model_names_are_not_mistaken_for_credentials(model: str) -> None:
    assert _check("llm/model", model) == []


def test_known_settings_drops_everything_else() -> None:
    stored = {
        "active": "s3",
        "_comment": "imported from the example",
        "api_key": "x",
        "s3": {"bucket": "b", "region": None, "secret_access_key": "x"},
        "gcs": "x",
        "local": {"base_path": {"password": "x"}},
        "azure": {"container": SECRETS[0]},
    }
    assert known_settings("storage", stored) == {
        "active": "s3",
        "s3": {"bucket": "b"},
        "local": {},
        "azure": {},
    }

    chunking = {"chunk_size": 9, "by_file_type": {"pdf": {"chunk_size": 5, "key": "x"}, "a": "x"}}
    assert known_settings("ingestion", {"chunking": chunking}) == {
        "chunking": {"chunk_size": 9, "by_file_type": {"pdf": {"chunk_size": 5}}}
    }
