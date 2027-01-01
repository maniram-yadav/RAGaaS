"""`OpenAIProvider` — `ILLMProvider` backed by OpenAI's chat completions API.

Self-registers under `"openai"` in `app.core.llm_provider_factory`.
"""

from __future__ import annotations

from typing import Any

import httpx
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from app.core.llm_provider_factory import register_llm_provider
from app.core.settings import get_settings
from app.domain.generation.errors import LLMProviderError
from app.domain.generation.llm import ILLMProvider
from app.infrastructure.llm.openai_compatible import OpenAICompatibleProvider


class OpenAIProvider(OpenAICompatibleProvider):
    """Generates text with an OpenAI chat model through `langchain-openai`."""

    _vendor = "OpenAI"

    def __init__(
        self,
        api_key: SecretStr,
        model: str,
        temperature: float,
        max_tokens: int,
        http_async_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Create the provider.

        Args:
            api_key: OpenAI API key.
            model: Chat model name, e.g. `gpt-4o-mini`.
            temperature: Default sampling temperature.
            max_tokens: Default limit on generated tokens.
            http_async_client: Custom HTTP client (used by tests to stay offline).

        Raises:
            LLMProviderError: if `api_key` is empty.
        """
        if not api_key.get_secret_value():
            raise LLMProviderError("OPENAI_API_KEY is not set")
        client = ChatOpenAI(api_key=api_key, model=model, http_async_client=http_async_client)
        super().__init__(client, model, temperature, max_tokens)


@register_llm_provider("openai")
def _build_openai_provider(llm_section: dict[str, Any]) -> ILLMProvider:
    """Registry builder: tunables from `system_config.llm`, API key from the env layer."""
    return OpenAIProvider(
        api_key=get_settings().openai_api_key,
        model=llm_section["model"],
        temperature=llm_section["temperature"],
        max_tokens=llm_section["max_tokens"],
    )
