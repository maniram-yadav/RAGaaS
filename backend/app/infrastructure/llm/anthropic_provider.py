"""`AnthropicProvider` — `ILLMProvider` backed by Anthropic's Messages API.

Self-registers under `"anthropic"` in `app.core.llm_provider_factory`.
"""

from __future__ import annotations

import re
from collections.abc import AsyncGenerator
from typing import Any, ClassVar

import anthropic
import httpx
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage
from pydantic import SecretStr

from app.core.llm_provider_factory import register_llm_provider
from app.core.settings import get_settings
from app.domain.generation.errors import LLMProviderError
from app.domain.generation.llm import ILLMProvider
from app.infrastructure.llm.base import BaseLLMProvider, Part, content_text

#: Claude models up to 4.6. Every later one rejects a request that sets a
#: temperature, so this list is complete and never needs a new model added.
_TAKES_TEMPERATURE = re.compile(
    r"claude-(?:instant|[23])\b.*|claude-(?:opus|sonnet|haiku)-4(?:-[0-6])?(?:-\d{8})?"
)
#: The SDK's own default. `ChatAnthropic` would otherwise wait forever.
_TIMEOUT_SECONDS = 600.0


class AnthropicProvider(BaseLLMProvider):
    """Generates text with a Claude model through `langchain-anthropic`.

    The temperature is left out for models that don't accept one.
    """

    _vendor = "Anthropic"
    # Once a response has started, the SDK lets connection errors through as `httpx` ones.
    _vendor_errors: ClassVar[tuple[type[Exception], ...]] = (
        anthropic.AnthropicError,
        httpx.HTTPError,
    )
    # A refusal can interrupt an answer, which leaves only part of one.
    _refusals = frozenset({"refusal"})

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
            api_key: Anthropic API key.
            model: Claude model name, e.g. `claude-haiku-4-5`.
            temperature: Default sampling temperature (0 to 1).
            max_tokens: Default limit on generated tokens, including any the
                model spends on thinking.
            http_async_client: Custom HTTP client (used by tests to stay offline).

        Raises:
            LLMProviderError: if `api_key` is empty.
        """
        if not api_key.get_secret_value():
            raise LLMProviderError("ANTHROPIC_API_KEY is not set")
        super().__init__(model, temperature, max_tokens)
        self._client = ChatAnthropic(
            api_key=api_key, model_name=model, timeout=_TIMEOUT_SECONDS, stop=None
        )
        if http_async_client is not None:
            # `ChatAnthropic` has no parameter for this.
            self._client._async_client = self._client._async_client.with_options(
                http_client=http_async_client
            )

    async def _request(self, prompt: str, temperature: float, max_tokens: int) -> Part:
        message = await self._client.ainvoke(
            prompt, max_tokens=max_tokens, **self._sampling(temperature)
        )
        usage = message.usage_metadata if isinstance(message, AIMessage) else None
        return Part(
            content_text(message.content),
            usage["total_tokens"] if usage else None,
            message.response_metadata.get("stop_reason"),
        )

    async def _request_stream(
        self, prompt: str, temperature: float, max_tokens: int
    ) -> AsyncGenerator[Part, None]:
        response = await self._client._async_client.messages.create(
            model=self._model,
            messages=[{"role": "user", "content": prompt}],
            max_tokens=max_tokens,
            stream=True,
            **self._sampling(temperature),
        )
        input_tokens = 0
        async with response:
            async for event in response:
                if event.type == "message_start":
                    input_tokens = event.message.usage.input_tokens
                elif event.type == "content_block_delta" and event.delta.type == "text_delta":
                    yield Part(event.delta.text)
                elif event.type == "message_delta":
                    yield Part(
                        tokens_used=input_tokens + event.usage.output_tokens,
                        finish_reason=event.delta.stop_reason,
                    )

    def _sampling(self, temperature: float) -> dict[str, Any]:
        return {"temperature": temperature} if _TAKES_TEMPERATURE.fullmatch(self._model) else {}

    def _describe(self, exc: anthropic.AnthropicError | httpx.HTTPError) -> str:
        details = [type(exc).__name__]
        if isinstance(exc, anthropic.APIStatusError):
            details.append(f"status={exc.status_code}")
            if exc.type:
                details.append(f"type={exc.type}")
        return " ".join(details)


@register_llm_provider("anthropic")
def _build_anthropic_provider(llm_section: dict[str, Any]) -> ILLMProvider:
    """Registry builder: tunables from `system_config.llm`, API key from the env layer."""
    return AnthropicProvider(
        api_key=get_settings().anthropic_api_key,
        model=llm_section["model"],
        temperature=llm_section["temperature"],
        max_tokens=llm_section["max_tokens"],
    )
