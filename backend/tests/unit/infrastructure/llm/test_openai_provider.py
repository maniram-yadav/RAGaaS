"""`OpenAIProvider` against a mocked OpenAI HTTP API.

The transport is mocked rather than the SDK, so the real `langchain-openai` and
`openai` code runs without any network access.
"""

from __future__ import annotations

import json
import traceback
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.domain.generation.errors import LLMProviderError
from app.domain.generation.llm import ILLMProvider, LLMResponse
from app.infrastructure.llm.openai_provider import OpenAIProvider

API_KEY = "sk-test-very-secret"


class FakeOpenAI:
    """Records requests and answers each with a fixed chat completion."""

    def __init__(
        self,
        content: str | None = "# Answer",
        finish_reason: str = "stop",
        usage: dict[str, int] | None = None,
    ) -> None:
        self.requests: list[httpx.Request] = []
        self._content = content
        self._finish_reason = finish_reason
        self._usage = usage

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        choice = {
            "index": 0,
            "message": {"role": "assistant", "content": self._content},
            "finish_reason": self._finish_reason,
        }
        return httpx.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "created": 0,
                "model": "gpt-test",
                "choices": [choice],
                **({"usage": self._usage} if self._usage else {}),
            },
        )

    def body(self) -> dict[str, Any]:
        [request] = self.requests
        return json.loads(request.content)


def _provider(handler: Callable[[httpx.Request], httpx.Response]) -> OpenAIProvider:
    return OpenAIProvider(
        api_key=SecretStr(API_KEY),
        model="gpt-test",
        temperature=0.3,
        max_tokens=256,
        http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def test_implements_the_interface() -> None:
    assert isinstance(_provider(FakeOpenAI()), ILLMProvider)


@pytest.mark.asyncio
async def test_generate_sends_the_prompt_with_configured_params_and_returns_the_text() -> None:
    api = FakeOpenAI(content="# Title\n\n- item\n")

    response = await _provider(api).generate("What is RAG?")

    assert response.text == "# Title\n\n- item\n"

    body = api.body()
    assert body["messages"] == [{"role": "user", "content": "What is RAG?"}]
    assert body["model"] == "gpt-test"
    assert body["temperature"] == 0.3
    assert body["max_tokens"] == 256
    assert api.requests[0].url.path == "/v1/chat/completions"
    assert api.requests[0].headers["authorization"] == f"Bearer {API_KEY}"


@pytest.mark.asyncio
async def test_reports_the_total_tokens_openai_counted() -> None:
    usage = {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}

    response = await _provider(FakeOpenAI("Hi", usage=usage)).generate("hello")

    assert response == LLMResponse("Hi", tokens_used=150)


@pytest.mark.asyncio
async def test_missing_usage_is_unknown_rather_than_zero() -> None:
    response = await _provider(FakeOpenAI("Hi", usage=None)).generate("hello")

    assert response.tokens_used is None


@pytest.mark.asyncio
async def test_per_call_params_override_the_configured_ones() -> None:
    """Temperature 0 is a real value, not "unset"."""
    api = FakeOpenAI()

    await _provider(api).generate("hello", temperature=0, max_tokens=10)

    assert api.body()["temperature"] == 0
    assert api.body()["max_tokens"] == 10


@pytest.mark.asyncio
async def test_overriding_one_param_keeps_the_other_and_does_not_persist() -> None:
    api = FakeOpenAI()
    provider = _provider(api)

    await provider.generate("first", max_tokens=10)
    await provider.generate("second")

    first, second = (json.loads(request.content) for request in api.requests)
    assert (first["temperature"], first["max_tokens"]) == (0.3, 10)
    assert (second["temperature"], second["max_tokens"]) == (0.3, 256)


@pytest.mark.asyncio
async def test_response_cut_short_by_the_token_limit_is_returned() -> None:
    api = FakeOpenAI(content="Partial", finish_reason="length")

    assert (await _provider(api).generate("hello")).text == "Partial"


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [None, "", " \n"])
async def test_response_without_text_is_an_error(content: str | None) -> None:
    api = FakeOpenAI(content=content, finish_reason="content_filter")

    with pytest.raises(LLMProviderError, match="no text .*content_filter"):
        await _provider(api).generate("hello")


@pytest.mark.asyncio
async def test_api_error_is_translated_without_leaking_the_key() -> None:
    def reject(_request: httpx.Request) -> httpx.Response:
        error = {"message": f"Incorrect API key provided: {API_KEY}", "code": "invalid_api_key"}
        return httpx.Response(401, json={"error": error})

    with pytest.raises(LLMProviderError) as caught:
        await _provider(reject).generate("hello")

    assert str(caught.value) == (
        "OpenAI generation request failed: AuthenticationError status=401 code=invalid_api_key"
    )
    assert caught.value.__context__ is None
    assert API_KEY not in "".join(traceback.format_exception(caught.value))


@pytest.mark.asyncio
async def test_connection_error_is_translated(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    # The SDK retries connection errors; don't wait out its real backoff.
    monkeypatch.setattr(
        "openai._base_client.BaseClient._calculate_retry_timeout", lambda *_args, **_kwargs: 0
    )

    with pytest.raises(LLMProviderError, match="APIConnectionError"):
        await _provider(fail).generate("hello")


def test_missing_api_key_is_a_clear_error() -> None:
    with pytest.raises(LLMProviderError, match="OPENAI_API_KEY"):
        OpenAIProvider(api_key=SecretStr(""), model="gpt-test", temperature=0, max_tokens=1)


def test_repr_does_not_reveal_the_key() -> None:
    provider = _provider(FakeOpenAI())

    assert API_KEY not in repr(provider)
    assert API_KEY not in repr(vars(provider))
