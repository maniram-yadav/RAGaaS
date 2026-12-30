"""`EmbeddingProviderFactory` — resolves the active `IEmbeddingProvider`.

Same registry pattern as `app.core.storage_factory`. A new provider is one new
module that calls `register_embedding_provider("<name>")` on its builder, plus
one new entry in `_EMBEDDING_PROVIDER_MODULES`.

The provider is selected by `system_config.llm.embedding_active`, not
`llm.active`: some LLM vendors (e.g. Anthropic) have no embeddings API, and
switching the chat model must not invalidate vectors that are already stored.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from importlib import import_module
from typing import Any

from app.core.config import ConfigService, get_config_service
from app.domain.processing.embedding import IEmbeddingProvider

EmbeddingProviderBuilder = Callable[[dict[str, Any]], IEmbeddingProvider]

#: provider name (matches `system_config.llm.embedding_active`) -> builder
#: taking the resolved `llm` section.
EMBEDDING_PROVIDER_REGISTRY: dict[str, EmbeddingProviderBuilder] = {}


def register_embedding_provider(
    provider: str,
) -> Callable[[EmbeddingProviderBuilder], EmbeddingProviderBuilder]:
    """Decorator registering a builder as the factory for `provider`."""

    def _decorator(builder: EmbeddingProviderBuilder) -> EmbeddingProviderBuilder:
        EMBEDDING_PROVIDER_REGISTRY[provider] = builder
        return builder

    return _decorator


#: Modules that self-register a builder when imported.
_EMBEDDING_PROVIDER_MODULES: tuple[str, ...] = (
    "app.infrastructure.embeddings.openai_provider",
)


def _ensure_registered() -> None:
    for module_name in _EMBEDDING_PROVIDER_MODULES:
        import_module(module_name)


class EmbeddingProviderFactory:
    """Resolves the currently-active `IEmbeddingProvider`."""

    def __init__(self, config_service: ConfigService | None = None) -> None:
        self._config_service = config_service or get_config_service()
        _ensure_registered()

    async def get(self) -> IEmbeddingProvider:
        """Return the provider for `system_config.llm.embedding_active`.

        Raises:
            ValueError: if no provider is registered under that name.
            EmbeddingProviderError: if the provider's credentials are missing.
        """
        # A Mongo section replaces the defaults wholesale, so an `llm` document
        # that omits the embedding keys needs them filled back in.
        section = {
            **self._config_service.default_section("llm"),
            **await self._config_service.get("llm"),
        }
        active = section["embedding_active"]
        try:
            builder = EMBEDDING_PROVIDER_REGISTRY[active]
        except KeyError as exc:
            known = sorted(EMBEDDING_PROVIDER_REGISTRY)
            raise ValueError(
                f"No embedding provider registered for {active!r}. Known providers: {known}"
            ) from exc
        return builder(section)


@lru_cache
def get_embedding_provider_factory() -> EmbeddingProviderFactory:
    """Return the process-wide cached `EmbeddingProviderFactory` (Singleton-via-DI)."""
    return EmbeddingProviderFactory()
