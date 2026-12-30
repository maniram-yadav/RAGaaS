"""`OpenAIProvider` — `ILLMProvider` backed by OpenAI's chat completions API.

Self-registers under `"openai"` in `app.core.llm_provider_factory`.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Any

import httpx
import openai
from langchain_core.messages import AIMessage, BaseMessage
from langchain_openai import ChatOpenAI
from openai.types.chat import ChatCompletionChunk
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
        message = await self._invoke(prompt, _overrides(temperature, max_tokens))
        text = message.content
        if not isinstance(text, str) or not text.strip():
            # E.g. a refusal, the content filter, or a limit hit before any output.
            finish_reason = message.response_metadata.get("finish_reason")
            raise LLMProviderError(f"OpenAI returned no text (finish_reason={finish_reason})")
        usage = message.usage_metadata if isinstance(message, AIMessage) else None
        return LLMResponse(text, usage["total_tokens"] if usage else None)

    async def stream(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncGenerator[str | LLMResponse, None]:
        text = ""
        tokens_used: int | None = None
        finish_reason: str | None = None
        async with aclosing(self._stream(prompt, _overrides(temperature, max_tokens))) as chunks:
            async for chunk in chunks:
                if chunk.usage:
                    tokens_used = chunk.usage.total_tokens
                for choice in chunk.choices:  # none in the chunk reporting the usage
                    finish_reason = choice.finish_reason or finish_reason
                    if choice.delta.content:
                        text += choice.delta.content
                        yield choice.delta.content
        if finish_reason is None:
            # The connection was closed early, so the text may be cut off anywhere.
            raise LLMProviderError("OpenAI ended the stream before the response was complete")
        if not text.strip():
            raise LLMProviderError(f"OpenAI returned no text (finish_reason={finish_reason})")
        yield LLMResponse(text, tokens_used)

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

    async def _stream(
        self, prompt: str, overrides: dict[str, Any]
    ) -> AsyncGenerator[ChatCompletionChunk, None]:
        """Stream from the model, converting errors as `_invoke` does.

        This uses the SDK client inside `ChatOpenAI`, because `ChatOpenAI.astream`
        leaves the HTTP response open until garbage collection when it is closed
        early. Once a response has started, the SDK lets connection errors
        through as `httpx` ones.
        """
        params: dict[str, Any] = {
            "model": self._model,
            "temperature": self._client.temperature,
            "max_tokens": self._client.max_tokens,
            **overrides,
        }
        try:
            response = await self._client.async_client.create(
                messages=[{"role": "user", "content": prompt}],
                stream=True,
                stream_options={"include_usage": True},
                **params,
            )
            async with response:
                async for chunk in response:
                    yield chunk
            return
        except (openai.OpenAIError, httpx.HTTPError) as exc:
            reason = _describe(exc)
        raise LLMProviderError(f"OpenAI generation request failed: {reason}")


def _overrides(temperature: float | None, max_tokens: int | None) -> dict[str, Any]:
    overrides: dict[str, Any] = {}
    if temperature is not None:
        overrides["temperature"] = temperature
    if max_tokens is not None:
        overrides["max_tokens"] = max_tokens
    return overrides


def _describe(exc: openai.OpenAIError | httpx.HTTPError) -> str:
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
