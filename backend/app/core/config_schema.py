"""What `system_config` may contain: the shape of every section, and which providers exist.

Only config writes are checked against it (STORY-050). Like `SECTION_DEFAULT_BUILDERS`,
a new section is one new model and one entry in `SECTION_SCHEMAS`. Which providers
exist comes from the registries of the factories, so a new one needs no change here.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, get_args, get_origin

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    model_validator,
)

from app.core import (
    embedding_provider_factory,
    llm_provider_factory,
    moderation_provider_factory,
    payment_provider_factory,
    repository_factory,
    storage_factory,
    vector_store_factory,
)
from app.domain.admin.errors import ConfigProblem
from app.domain.billing.errors import PaymentProviderError
from app.domain.generation.errors import LLMProviderError
from app.domain.ingestion.errors import UnsupportedFileTypeError
from app.domain.ingestion.loaders.factory import LoaderFactory
from app.domain.processing.chunking import ChunkingSettings
from app.domain.processing.errors import EmbeddingProviderError
from app.domain.safety.moderation import ModerationProviderError

Registry = Mapping[str, Callable[[dict[str, Any]], object]]


# --- Which providers exist -----------------------------------------------------


def _storage_backends() -> Registry:
    storage_factory._ensure_registered()
    return storage_factory.STORAGE_SERVICE_REGISTRY


def _llm_providers() -> Registry:
    llm_provider_factory._ensure_registered()
    return llm_provider_factory.LLM_PROVIDER_REGISTRY


def _embedding_providers() -> Registry:
    embedding_provider_factory._ensure_registered()
    return embedding_provider_factory.EMBEDDING_PROVIDER_REGISTRY


def _moderation_providers() -> Registry:
    moderation_provider_factory._ensure_registered()
    return moderation_provider_factory.MODERATION_PROVIDER_REGISTRY


def _vector_stores() -> Registry:
    vector_store_factory._ensure_registered()
    return vector_store_factory.VECTOR_STORE_REGISTRY


def _payment_providers() -> Registry:
    payment_provider_factory._ensure_registered()
    return payment_provider_factory.PAYMENT_PROVIDER_REGISTRY


def _one_of(available: Callable[[], Collection[str]]) -> AfterValidator:
    def _check(name: str) -> str:
        names = available()
        if name not in names:
            raise ValueError(f"Unknown provider. Available: {', '.join(sorted(names))}")
        return name

    return AfterValidator(_check)


# --- Texts ---------------------------------------------------------------------

#: The usual shapes of credentials. A last resort against pasting one into the wrong
#: field: many credentials have no recognizable shape.
_SECRET = re.compile(
    r"\b(sk|rk|pk)[-_][\w-]{16,}"  # OpenAI, Anthropic, Stripe
    r"|\bwhsec_\w+"
    r"|\b(AKIA|ASIA)[0-9A-Z]{16}\b"  # AWS
    r"|\bAIza[\w-]{30,}"  # Google
    r"|AccountKey=|SharedAccessSignature="  # Azure
    r"|-----BEGIN "
    r"|\beyJ[\w-]+\.[\w-]+\."  # JWT
    r"|://[^/\s:@]*:[^/\s@]+@"  # A URL with a password
)


def _looks_like_secret(value: object) -> bool:
    return _SECRET.search(str(value)) is not None


def _check_text(value: str) -> str:
    if _looks_like_secret(value):
        raise ValueError("Looks like a credential. Those are only read from the environment")
    if not value.isprintable() or value != value.strip():
        raise ValueError("Must not contain control characters or surrounding whitespace")
    return value


def _check_extension(extension: str) -> str:
    try:
        LoaderFactory.get_loader(extension)
    except UnsupportedFileTypeError:
        raise ValueError("Unsupported file type. Expected an extension such as .pdf") from None
    return extension


def _check_file_type(file_type: str) -> str:
    if not re.fullmatch("[a-z0-9]+", file_type):
        raise ValueError("Expected a lowercase extension without the dot, such as pdf")
    _check_extension(f".{file_type}")
    return file_type


Text = Annotated[str, Field(max_length=1024), AfterValidator(_check_text)]
RequiredText = Annotated[Text, Field(min_length=1)]
Count = Annotated[int, Field(ge=1, le=2**31 - 1)]


# --- The sections --------------------------------------------------------------


class _Schema(BaseModel):
    # Strict, because most readers of the config don't convert anything.
    model_config = ConfigDict(extra="forbid", strict=True)


class _Db(_Schema):
    active: Annotated[str, _one_of(repository_factory.available_backends)]


class _LocalStorage(_Schema):
    base_path: RequiredText


class _S3Storage(_Schema):
    bucket: Text
    region: Text


class _GcsStorage(_Schema):
    bucket: Text


class _AzureStorage(_Schema):
    container: Text


class _Storage(_Schema):
    active: Annotated[str, _one_of(_storage_backends)]
    local: _LocalStorage
    # May be empty while another backend is active; `_PROVIDERS` checks the active one.
    s3: _S3Storage
    gcs: _GcsStorage
    azure: _AzureStorage


class _Llm(_Schema):
    active: Annotated[str, _one_of(_llm_providers)]
    model: RequiredText
    temperature: Annotated[float, Field(ge=0, le=2, allow_inf_nan=False)]
    max_tokens: Count
    embedding_active: Annotated[str, _one_of(_embedding_providers)]
    embedding_model: RequiredText


class _Payment(_Schema):
    active: Annotated[str, _one_of(_payment_providers)]


class _VectorStore(_Schema):
    active: Annotated[str, _one_of(_vector_stores)]


class _Retrieval(_Schema):
    top_k: Count


class _RateLimit(_Schema):
    requests_per_minute: Count
    org_requests_per_minute: Count


class _Moderation(_Schema):
    active: Annotated[str, _one_of(_moderation_providers)]


class _Safety(_Schema):
    max_message_length: Count
    rate_limit: _RateLimit
    moderation: _Moderation


class _ChunkingOverride(_Schema):
    chunk_size: Count | None = None
    chunk_overlap: Annotated[int, Field(ge=0)] | None = None


class _Chunking(_Schema):
    chunk_size: Count
    chunk_overlap: Annotated[int, Field(ge=0)]
    by_file_type: dict[Annotated[str, AfterValidator(_check_file_type)], _ChunkingOverride]

    @model_validator(mode="after")
    def _check_sizes(self) -> _Chunking:
        ChunkingSettings.from_section(self.model_dump(exclude_none=True))
        return self


class _Ingestion(_Schema):
    max_upload_size_bytes: Count
    allowed_extensions: Annotated[
        list[Annotated[str, AfterValidator(_check_extension)]], Field(min_length=1)
    ]
    chunking: _Chunking


#: Section -> its shape. Every setting is required: a section replaces its env
#: defaults as a whole, so one that lacks a setting would be incomplete.
SECTION_SCHEMAS: dict[str, type[BaseModel]] = {
    "db": _Db,
    "storage": _Storage,
    "llm": _Llm,
    "payment": _Payment,
    "vectorstore": _VectorStore,
    "retrieval": _Retrieval,
    "safety": _Safety,
    "ingestion": _Ingestion,
}


# --- Whether a provider can be used --------------------------------------------


@dataclass(frozen=True, slots=True)
class _ProviderSetting:
    """A setting that selects a provider, whose builder gets the object around it."""

    path: tuple[str, ...]
    registry: Callable[[], Registry]


_PROVIDERS: tuple[_ProviderSetting, ...] = (
    _ProviderSetting(("storage", "active"), _storage_backends),
    _ProviderSetting(("llm", "active"), _llm_providers),
    _ProviderSetting(("llm", "embedding_active"), _embedding_providers),
    _ProviderSetting(("payment", "active"), _payment_providers),
    _ProviderSetting(("vectorstore", "active"), _vector_stores),
    _ProviderSetting(("safety", "moderation", "active"), _moderation_providers),
)

#: What the builders raise if a setting or credential is missing.
_NOT_USABLE = (
    ValueError,
    LLMProviderError,
    EmbeddingProviderError,
    ModerationProviderError,
    PaymentProviderError,
)


def _check_providers(
    section: str, values: dict[str, Any], previous: dict[str, Any]
) -> list[ConfigProblem]:
    """Build each newly selected or reconfigured provider, which makes no request.

    One that stays the same isn't built: other settings must stay changeable even
    if its credentials are missing.
    """
    problems = []
    for provider in _PROVIDERS:
        if provider.path[0] != section:
            continue
        *parents, key = provider.path[1:]
        before = previous
        for parent in parents:
            values, before = values[parent], before.get(parent) or {}
        name = values[key]
        if (name, values.get(name)) == (before.get(key), before.get(name)):
            continue
        try:
            provider.registry()[name](values)
        except _NOT_USABLE as exc:
            problems.append(ConfigProblem(provider.path, f"Can't be used: {exc}"))
    return problems


# --- Used by the admin config API ----------------------------------------------


def check_section(
    section: str, values: dict[str, Any], previous: dict[str, Any]
) -> list[ConfigProblem]:
    """Everything wrong with `values` as the new, complete `section`.

    The messages never contain a value, as that could be a misplaced credential.
    """
    try:
        SECTION_SCHEMAS[section].model_validate(values)
    except ValidationError as exc:
        return [
            ConfigProblem(
                (section, *(str(part) for part in error["loc"])),
                "Unknown setting. Credentials are only read from the environment"
                if error["type"] == "extra_forbidden"
                else error["msg"].removeprefix("Value error, "),
            )
            for error in exc.errors(include_input=False, include_url=False)
        ]
    return _check_providers(section, values, previous)


def known_settings(section: str, values: dict[str, Any]) -> dict[str, Any]:
    """`values` without what is not a setting of `section` or looks like a credential."""
    return _known(SECTION_SCHEMAS[section], values)


def _known(annotation: Any, values: dict[str, Any]) -> dict[str, Any]:
    if get_origin(annotation) is dict:
        fields = dict.fromkeys(values, get_args(annotation)[1])
    else:
        fields = {name: field.annotation for name, field in annotation.model_fields.items()}
    known: dict[str, Any] = {}
    for name in fields.keys() & values.keys():
        nested = get_origin(fields[name]) is dict or hasattr(fields[name], "model_fields")
        value = values[name]
        if value is None:
            continue
        if nested and isinstance(value, dict):
            known[name] = _known(fields[name], value)
        elif not nested and not isinstance(value, dict) and not _looks_like_secret(value):
            known[name] = value
    return known
