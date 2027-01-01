"""`OllamaProvider` — `ILLMProvider` backed by models running on an Ollama server.

Self-registers under `"ollama"` in `app.core.llm_provider_factory`.
"""

from __future__ import annotations

import json
from collections.abc import AsyncGenerator
from contextlib import aclosing
from typing import Any, ClassVar, cast

import httpx
import ollama
from langchain_core.messages import AIMessage
from langchain_ollama import ChatOllama

from app.core.llm_provider_factory import register_llm_provider
from app.core.settings import get_settings
from app.domain.generation.errors import LLMProviderError
from app.domain.generation.llm import ILLMProvider
from app.infrastructure.llm.base import BaseLLMProvider, Part, content_text

#: As long as the other vendors' SDKs wait. Ollama's own would wait forever.
_TIMEOUT = httpx.Timeout(600, connect=5)
#: A provider is built per request and never closed, so an idle connection would
#: stay open for as long as the process runs.
_LIMITS = httpx.Limits(max_keepalive_connections=0)


class OllamaProvider(BaseLLMProvider):
    """Generates text with a local model through `langchain-ollama`.

    Thinking is switched off: it would use up `max_tokens`, and answers don't show it.
    """

    _vendor = "Ollama"
    _vendor_errors: ClassVar[tuple[type[Exception], ...]] = (
        ollama.ResponseError,
        httpx.HTTPError,
        ConnectionError,
        json.JSONDecodeError,  # the URL is some other server's
    )

    def __init__(
        self,
        base_url: str,
        model: str,
        temperature: float,
        max_tokens: int,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Create the provider.

        Args:
            base_url: URL of the Ollama server, e.g. `http://localhost:11434`.
            model: Name of a model already pulled on that server, e.g. `llama3.1`.
            temperature: Default sampling temperature.
            max_tokens: Default limit on generated tokens.
            transport: Custom HTTP transport (used by tests to stay offline).

        Raises:
            LLMProviderError: if `base_url` is empty.
        """
        if not base_url:
            raise LLMProviderError("OLLAMA_BASE_URL is not set")
        super().__init__(model, temperature, max_tokens)
        self._client = ChatOllama(
            base_url=base_url,
            model=model,
            async_client_kwargs={"timeout": _TIMEOUT, "limits": _LIMITS, "transport": transport},
        )

    async def _request(self, prompt: str, temperature: float, max_tokens: int) -> Part:
        message = await self._client.ainvoke(
            prompt, options=_options(temperature, max_tokens), think=False
        )
        usage = message.usage_metadata if isinstance(message, AIMessage) else None
        return Part(
            content_text(message.content),
            usage["total_tokens"] if usage else None,
            _finish_reason(message.response_metadata),
        )

    async def _request_stream(
        self, prompt: str, temperature: float, max_tokens: int
    ) -> AsyncGenerator[Part, None]:
        response = await self._client._async_client.chat(
            model=self._model,
            messages=[{"role": "user", "content": prompt}],
            options=_options(temperature, max_tokens),
            think=False,
            stream=True,
        )
        # It is typed as a mere iterator, which could not be closed.
        async with aclosing(cast(AsyncGenerator[ollama.ChatResponse, None], response)) as chunks:
            async for chunk in chunks:
                yield Part(
                    chunk.message.content or "",
                    _total(chunk.prompt_eval_count, chunk.eval_count),
                    _finish_reason(chunk),
                )

    def _describe(self, exc: Exception) -> str:
        details = [type(exc).__name__]
        # Errors reported in the middle of a response have no status of their own.
        if isinstance(exc, ollama.ResponseError) and exc.status_code > 0:
            details.append(f"status={exc.status_code}")
        return " ".join(details)


def _options(temperature: float, max_tokens: int) -> dict[str, Any]:
    return {"temperature": temperature, "num_predict": max_tokens}


def _total(prompt_tokens: int | None, output_tokens: int | None) -> int | None:
    """Unknown unless both were reported, which only the last part does."""
    if prompt_tokens is None or output_tokens is None:
        return None
    return prompt_tokens + output_tokens


def _finish_reason(reply: Any) -> str | None:
    """Only the last part of a complete reply is marked as done."""
    return (reply.get("done_reason") or "done") if reply.get("done") else None


@register_llm_provider("ollama")
def _build_ollama_provider(llm_section: dict[str, Any]) -> ILLMProvider:
    """Registry builder: tunables from `system_config.llm`, server URL from the env layer."""
    return OllamaProvider(
        base_url=get_settings().ollama_base_url,
        model=llm_section["model"],
        temperature=llm_section["temperature"],
        max_tokens=llm_section["max_tokens"],
    )
