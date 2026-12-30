"""`OpenAIProvider` — `ILLMProvider` backed by OpenAI's chat completions API.

Self-registers under `"openai"` in `app.core.llm_provider_factory`.
"""

from __future__ import annotations

from typing import Any

import httpx
import openai
from langchain_core.messages import AIMessage, BaseMessage
from langchain_openai import ChatOpenAI
from pydantic import SecretStr

from app.core.llm_provider_factory import register_llm_provider
from app.core.settings import get_settings
from app.domain.generation.errors import LLMProviderError
from app.domain.generation.llm import ILLMProvider, LLMResponse


class OpenAIProvider(ILLMProvider):
    """Generates text with an OpenAI chat model through `langchain-openai`."""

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
        self._model = model
        self._client = ChatOpenAI(
            api_key=api_key,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            http_async_client=http_async_client,
        )

    @property
    def model(self) -> str:
        """The configured chat model name."""
        return self._model

    async def generate(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        overrides: dict[str, Any] = {}
        if temperature is not None:
            overrides["temperature"] = temperature
        if max_tokens is not None:
            overrides["max_tokens"] = max_tokens

        message = await self._invoke(prompt, overrides)
        text = message.content
        if not isinstance(text, str) or not text.strip():
            # E.g. a refusal, the content filter, or a limit hit before any output.
            finish_reason = message.response_metadata.get("finish_reason")
            raise LLMProviderError(f"OpenAI returned no text (finish_reason={finish_reason})")
        usage = message.usage_metadata if isinstance(message, AIMessage) else None
        return LLMResponse(text, usage["total_tokens"] if usage else None)

    async def _invoke(self, prompt: str, overrides: dict[str, Any]) -> BaseMessage:
        """Call the model, converting SDK errors to `LLMProviderError`.

        OpenAI's own message is dropped because it can quote part of the API key
        (401s). Raising outside the `except` block keeps the original exception
        out of `__context__`, so it can't reach a logged traceback either.
        """
        try:
            return await self._client.ainvoke(prompt, **overrides)
        except openai.OpenAIError as exc:
            reason = _describe(exc)
        raise LLMProviderError(f"OpenAI generation request failed: {reason}")


def _describe(exc: openai.OpenAIError) -> str:
    details = [type(exc).__name__]
    if isinstance(exc, openai.APIStatusError):
        details.append(f"status={exc.status_code}")
    if isinstance(exc, openai.APIError) and exc.code:
        details.append(f"code={exc.code}")
    return " ".join(details)


@register_llm_provider("openai")
def _build_openai_provider(llm_section: dict[str, Any]) -> ILLMProvider:
    """Registry builder: tunables from `system_config.llm`, API key from the env layer."""
    return OpenAIProvider(
        api_key=get_settings().openai_api_key,
        model=llm_section["model"],
        temperature=llm_section["temperature"],
        max_tokens=llm_section["max_tokens"],
    )
