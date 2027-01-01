"""Shared by the providers whose API is OpenAI's chat completions API."""

from __future__ import annotations

from collections.abc import AsyncGenerator
from typing import ClassVar

import httpx
import openai
from langchain_core.messages import AIMessage
from langchain_openai import ChatOpenAI

from app.infrastructure.llm.base import BaseLLMProvider, Part, content_text


class OpenAICompatibleProvider(BaseLLMProvider):
    """Generates text through a `ChatOpenAI` that the subclass points at its service."""

    # Once a response has started, the SDK lets connection errors through as `httpx` ones.
    _vendor_errors: ClassVar[tuple[type[Exception], ...]] = (openai.OpenAIError, httpx.HTTPError)

    def __init__(self, client: ChatOpenAI, model: str, temperature: float, max_tokens: int) -> None:
        super().__init__(model, temperature, max_tokens)
        self._client = client

    async def _request(self, prompt: str, temperature: float, max_tokens: int) -> Part:
        message = await self._client.ainvoke(prompt, temperature=temperature, max_tokens=max_tokens)
        usage = message.usage_metadata if isinstance(message, AIMessage) else None
        return Part(
            content_text(message.content),
            usage["total_tokens"] if usage else None,
            message.response_metadata.get("finish_reason"),
        )

    async def _request_stream(
        self, prompt: str, temperature: float, max_tokens: int
    ) -> AsyncGenerator[Part, None]:
        response = await self._client.async_client.create(
            model=self._model,
            messages=[{"role": "user", "content": prompt}],
            temperature=temperature,
            max_tokens=max_tokens,
            stream=True,
            stream_options={"include_usage": True},
        )
        async with response:
            async for chunk in response:
                if chunk.usage:
                    yield Part(tokens_used=chunk.usage.total_tokens)
                for choice in chunk.choices:  # none in the chunk reporting the usage
                    yield Part(choice.delta.content or "", finish_reason=choice.finish_reason)

    def _describe(self, exc: openai.OpenAIError | httpx.HTTPError) -> str:
        details = [type(exc).__name__]
        if isinstance(exc, openai.APIStatusError):
            details.append(f"status={exc.status_code}")
        if isinstance(exc, openai.APIError) and exc.code:
            details.append(f"code={exc.code}")
        return " ".join(details)
