"""`AzureOpenAIProvider` — `ILLMProvider` backed by a model deployed on Azure OpenAI.

Self-registers under `"azure_openai"` in `app.core.llm_provider_factory`.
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

_API_PATH = "/openai/v1"


class AzureOpenAIProvider(OpenAICompatibleProvider):
    """Generates text with an Azure OpenAI deployment through `langchain-openai`.

    This uses Azure's `v1` API, which Microsoft recommends calling with the plain
    OpenAI client. `AzureChatOpenAI` is for the older API, which needs a dated
    `api-version`.
    """

    _vendor = "Azure OpenAI"

    def __init__(
        self,
        api_key: SecretStr,
        endpoint: str,
        model: str,
        temperature: float,
        max_tokens: int,
        http_async_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Create the provider.

        Args:
            api_key: Key of the Azure OpenAI resource.
            endpoint: URL of the resource, e.g. `https://my-resource.openai.azure.com`.
            model: Name of the *deployment*, which can differ from the model's.
            temperature: Default sampling temperature.
            max_tokens: Default limit on generated tokens.
            http_async_client: Custom HTTP client (used by tests to stay offline).

        Raises:
            LLMProviderError: if `api_key` or `endpoint` is empty.
        """
        if not api_key.get_secret_value():
            raise LLMProviderError("AZURE_OPENAI_API_KEY is not set")
        if not endpoint:
            raise LLMProviderError("AZURE_OPENAI_ENDPOINT is not set")
        client = ChatOpenAI(
            api_key=api_key,
            base_url=endpoint.rstrip("/").removesuffix(_API_PATH) + _API_PATH,
            model=model,
            http_async_client=http_async_client,
        )
        super().__init__(client, model, temperature, max_tokens)


@register_llm_provider("azure_openai")
def _build_azure_openai_provider(llm_section: dict[str, Any]) -> ILLMProvider:
    """Registry builder: tunables from `system_config.llm`, credentials from the env layer."""
    settings = get_settings()
    return AzureOpenAIProvider(
        api_key=settings.azure_openai_api_key,
        endpoint=settings.azure_openai_endpoint,
        model=llm_section["model"],
        temperature=llm_section["temperature"],
        max_tokens=llm_section["max_tokens"],
    )
