"""What is specific to `OllamaProvider`; `tests/contract` covers the rest."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from app.domain.generation import LLMProviderError, LLMResponse
from app.infrastructure.llm.ollama_provider import OllamaProvider
from tests.contract.llm_backends import Ending, FakeOllama


class CachingOllama(FakeOllama):
    """Leaves out the prompt's tokens, as Ollama can when it has the prompt cached."""

    def _totals(self) -> dict[str, Any]:
        totals = super()._totals()
        del totals["prompt_eval_count"]
        return totals


async def test_asks_the_configured_server_not_to_think() -> None:
    api = FakeOllama()
    provider = api.provider()

    await provider.generate("hello")
    _ = [piece async for piece in provider.stream("hello")]

    for request in api.http_requests:
        assert str(request.url) == "http://ollama:11434/api/chat"
        assert json.loads(request.content)["think"] is False


async def test_an_incomplete_token_count_is_unknown() -> None:
    provider = CachingOllama().provider()

    assert await provider.generate("hello") == LLMResponse("ok", tokens_used=None)
    assert [piece async for piece in provider.stream("hello")] == ["ok", LLMResponse("ok", None)]


@pytest.mark.parametrize("ending", [Ending.CUT_OFF, Ending.ERROR, Ending.CONNECTION_LOST])
async def test_generate_rejects_a_reply_that_breaks_off(ending: Ending) -> None:
    """`langchain-ollama` streams internally, so this can happen here as well."""
    api = FakeOllama()
    api.ending = ending

    with pytest.raises(LLMProviderError):
        await api.provider().generate("hello")


async def test_a_server_that_is_not_ollama_is_an_error() -> None:
    def respond(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html></html>")

    provider = OllamaProvider("http://x", "llama3.1", 0, 1, httpx.MockTransport(respond))

    with pytest.raises(LLMProviderError, match="JSONDecodeError"):
        await provider.generate("hello")
    with pytest.raises(LLMProviderError, match="JSONDecodeError"):
        _ = [piece async for piece in provider.stream("hello")]


async def test_leaves_no_connection_open() -> None:
    """Providers are never closed, so one connection per answer would pile up."""
    closed = asyncio.Event()
    fake = FakeOllama()
    body = fake.piece("Hi") + fake.last()

    async def serve(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        head = (await reader.readuntil(b"\r\n\r\n")).decode().lower()
        length = int(head.split("content-length: ")[1].split("\r\n")[0])
        await reader.readexactly(length)
        writer.write(f"HTTP/1.1 200 OK\r\ncontent-length: {len(body)}\r\n\r\n{body}".encode())
        await writer.drain()
        if await reader.read() == b"":  # only the client closes the connection
            closed.set()
        writer.close()

    async with await asyncio.start_server(serve, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        provider = OllamaProvider(f"http://127.0.0.1:{port}", "llama3.1", 0, 1)

        assert (await provider.generate("hello")).text == "Hi"
        await asyncio.wait_for(closed.wait(), timeout=5)


def test_missing_url_is_a_clear_error() -> None:
    with pytest.raises(LLMProviderError, match="OLLAMA_BASE_URL"):
        OllamaProvider("", "llama3.1", 0, 1)
