"""`LLMProviderFactory` — resolves the active `ILLMProvider`.

Same registry pattern as `app.core.embedding_provider_factory`. A new provider
is one new module that calls `register_llm_provider("<name>")` on its builder,
plus one new entry in `_LLM_PROVIDER_MODULES`.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from importlib import import_module
from typing import Any

from app.core.config import ConfigService, get_config_service
from app.domain.generation.llm import ILLMProvider

LLMProviderBuilder = Callable[[dict[str, Any]], ILLMProvider]

#: provider name (matches `system_config.llm.active`) -> builder taking the
#: resolved `llm` section.
LLM_PROVIDER_REGISTRY: dict[str, LLMProviderBuilder] = {}


def register_llm_provider(
    provider: str,
) -> Callable[[LLMProviderBuilder], LLMProviderBuilder]:
    """Decorator registering a builder as the factory for `provider`."""

    def _decorator(builder: LLMProviderBuilder) -> LLMProviderBuilder:
        LLM_PROVIDER_REGISTRY[provider] = builder
        return builder

    return _decorator


#: Modules that self-register a builder when imported.
_LLM_PROVIDER_MODULES: tuple[str, ...] = (
    "app.infrastructure.llm.openai_provider",
    "app.infrastructure.llm.anthropic_provider",
    "app.infrastructure.llm.azure_openai_provider",
    "app.infrastructure.llm.ollama_provider",
)


def _ensure_registered() -> None:
    for module_name in _LLM_PROVIDER_MODULES:
        import_module(module_name)


class LLMProviderFactory:
    """Resolves the currently-active `ILLMProvider`."""

    def __init__(self, config_service: ConfigService | None = None) -> None:
        self._config_service = config_service or get_config_service()
        _ensure_registered()

    async def get(self) -> ILLMProvider:
        """Return the provider for `system_config.llm.active`.

        Raises:
            ValueError: if no provider is registered under that name.
            LLMProviderError: if the provider's credentials are missing.
        """
        # A Mongo section replaces the defaults wholesale, so an `llm` document
        # that omits some keys needs them filled back in.
        section = {
            **self._config_service.default_section("llm"),
            **await self._config_service.get("llm"),
        }
        active = section["active"]
        try:
            builder = LLM_PROVIDER_REGISTRY[active]
        except KeyError as exc:
            known = sorted(LLM_PROVIDER_REGISTRY)
            raise ValueError(
                f"No LLM provider registered for {active!r}. Known providers: {known}"
            ) from exc
        return builder(section)


@lru_cache
def get_llm_provider_factory() -> LLMProviderFactory:
    """Return the process-wide cached `LLMProviderFactory` (Singleton-via-DI)."""
    return LLMProviderFactory()
