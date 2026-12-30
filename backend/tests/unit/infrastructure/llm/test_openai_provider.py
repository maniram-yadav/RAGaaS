"""`OpenAIProvider` against a mocked OpenAI HTTP API.

The transport is mocked rather than the SDK, so the real `langchain-openai` and
`openai` code runs without any network access.
"""

from __future__ import annotations

import json
import traceback
from collections.abc import AsyncIterator, Callable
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


class SSEBody(httpx.AsyncByteStream):
    """A streamed response body; an `Exception` among the parts is raised."""

    def __init__(self, *parts: dict[str, Any] | str | Exception) -> None:
        self._parts = parts
        self.sent = 0
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for part in self._parts:
            if isinstance(part, Exception):
                raise part
            self.sent += 1
            data = part if isinstance(part, str) else json.dumps(part)
            yield f"data: {data}\n\n".encode()

    async def aclose(self) -> None:
        self.closed = True


def _chunk(content: str | None = None, finish_reason: str | None = None) -> dict[str, Any]:
    delta = {} if content is None else {"content": content}
    choice = {"index": 0, "delta": delta, "finish_reason": finish_reason}
    return {**_CHUNK, "choices": [choice]}


_CHUNK = {"id": "1", "object": "chat.completion.chunk", "created": 0, "model": "gpt-test"}
_USAGE = {"prompt_tokens": 120, "completion_tokens": 30, "total_tokens": 150}
_USAGE_CHUNK = {**_CHUNK, "choices": [], "usage": _USAGE}


def _streaming_provider(
    *parts: dict[str, Any] | str | Exception,
) -> tuple[OpenAIProvider, SSEBody, list[dict[str, Any]]]:
    body = SSEBody(*parts)
    requests: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=body)

    return _provider(respond), body, requests


async def test_stream_yields_the_pieces_then_the_whole_response() -> None:
    provider, body, _ = _streaming_provider(
        _chunk(""), _chunk("# Hi\n"), _chunk(" there"), _chunk(None, "stop"), _USAGE_CHUNK, "[DONE]"
    )

    pieces = [piece async for piece in provider.stream("hello")]

    assert pieces == ["# Hi\n", " there", LLMResponse("# Hi\n there", tokens_used=150)]
    assert body.closed


async def test_stream_sends_the_configured_params_or_their_overrides() -> None:
    provider, _, requests = _streaming_provider(_chunk("Hi", "stop"), "[DONE]")

    [_, response] = [piece async for piece in provider.stream("hello")]
    assert response == LLMResponse("Hi", tokens_used=None)
    _ = [piece async for piece in provider.stream("hello", temperature=0, max_tokens=9)]

    first, second = requests
    assert first["messages"] == [{"role": "user", "content": "hello"}]
    assert (first["stream"], first["stream_options"]) == (True, {"include_usage": True})
    assert (first["temperature"], first["max_tokens"]) == (0.3, 256)
    assert (second["temperature"], second["max_tokens"]) == (0, 9)


async def test_stream_yields_a_piece_before_the_next_one_is_received() -> None:
    provider, body, _ = _streaming_provider(_chunk("a"), _chunk("b"), _chunk("c", "stop"), "[DONE]")
    stream = provider.stream("hello")

    assert await anext(stream) == "a"
    assert body.sent == 1

    await stream.aclose()


async def test_closing_the_stream_closes_the_http_response() -> None:
    provider, body, _ = _streaming_provider(_chunk("a"), _chunk("b", "stop"), "[DONE]")
    stream = provider.stream("hello")
    await anext(stream)
    assert not body.closed

    await stream.aclose()

    assert body.closed
    assert body.sent == 1


@pytest.mark.parametrize(
    ("ending", "message"),
    [
        ({"error": {"message": f"bad key {API_KEY}", "code": "server_error"}}, "APIError"),
        (httpx.ReadError(f"reset {API_KEY}"), "ReadError"),
        (httpx.RemoteProtocolError("incomplete chunked read"), "RemoteProtocolError"),
        ("[DONE]", "before the response was complete"),
    ],
)
async def test_a_stream_that_breaks_off_is_an_error_and_yields_no_response(
    ending: dict[str, Any] | str | Exception, message: str
) -> None:
    provider, body, _ = _streaming_provider(_chunk("Half an ans"), ending)
    pieces = []

    with pytest.raises(LLMProviderError, match=message) as caught:
        async for piece in provider.stream("hello"):
            pieces.append(piece)

    assert pieces == ["Half an ans"]
    assert API_KEY not in "".join(traceback.format_exception(caught.value))
    assert body.closed


async def test_a_stream_without_text_is_an_error() -> None:
    provider, _, _ = _streaming_provider(_chunk(None, "content_filter"), "[DONE]")

    with pytest.raises(LLMProviderError, match="no text .*content_filter"):
        _ = [piece async for piece in provider.stream("hello")]


async def test_a_rejected_stream_request_is_translated() -> None:
    def reject(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": {"message": API_KEY, "code": "invalid_api_key"}})

    with pytest.raises(LLMProviderError, match="AuthenticationError status=401") as caught:
        _ = [piece async for piece in _provider(reject).stream("hello")]

    assert API_KEY not in "".join(traceback.format_exception(caught.value))
