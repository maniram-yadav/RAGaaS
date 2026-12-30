"""`OpenAIEmbeddingProvider` against a mocked OpenAI HTTP API.

The transport is mocked rather than the SDK, so the real `langchain-openai` and
`openai` code runs without any network access.
"""

from __future__ import annotations

import json
import traceback
from collections.abc import Callable

import httpx
import pytest
from pydantic import SecretStr

from app.domain.processing.embedding import IEmbeddingProvider
from app.domain.processing.errors import EmbeddingProviderError
from app.infrastructure.embeddings.openai_provider import OpenAIEmbeddingProvider

API_KEY = "sk-test-very-secret"


class FakeOpenAI:
    """Records requests and embeds each text as `[len(text), 0.5]`."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        body = json.loads(request.content)
        data = [
            {"object": "embedding", "index": i, "embedding": [float(len(text)), 0.5]}
            for i, text in enumerate(body["input"])
        ]
        usage = {"prompt_tokens": 1, "total_tokens": 1}
        return httpx.Response(
            200, json={"object": "list", "model": body["model"], "data": data, "usage": usage}
        )

    def bodies(self) -> list[dict]:
        return [json.loads(request.content) for request in self.requests]


def _provider(handler: Callable[[httpx.Request], httpx.Response]) -> OpenAIEmbeddingProvider:
    return OpenAIEmbeddingProvider(
        api_key=SecretStr(API_KEY),
        model="text-embedding-3-large",
        http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )


def test_implements_the_interface() -> None:
    assert isinstance(_provider(FakeOpenAI()), IEmbeddingProvider)


@pytest.mark.asyncio
async def test_embed_documents_returns_one_vector_per_text_in_order() -> None:
    api = FakeOpenAI()

    vectors = await _provider(api).embed_documents(["a", "bbb", "cc"])

    assert vectors == [[1.0, 0.5], [3.0, 0.5], [2.0, 0.5]]
    [body] = api.bodies()
    assert body["input"] == ["a", "bbb", "cc"]
    assert body["model"] == "text-embedding-3-large"
    assert api.requests[0].headers["authorization"] == f"Bearer {API_KEY}"


@pytest.mark.asyncio
async def test_embed_query_returns_a_single_vector() -> None:
    api = FakeOpenAI()

    assert await _provider(api).embed_query("hello") == [5.0, 0.5]
    assert api.bodies()[0]["input"] == ["hello"]


@pytest.mark.asyncio
async def test_embed_documents_with_no_texts_makes_no_request() -> None:
    api = FakeOpenAI()

    assert await _provider(api).embed_documents([]) == []
    assert api.requests == []


@pytest.mark.asyncio
async def test_large_inputs_are_split_into_batches_preserving_order() -> None:
    api = FakeOpenAI()
    texts = ["x" * (i + 1) for i in range(600)]

    vectors = await _provider(api).embed_documents(texts)

    assert [vector[0] for vector in vectors] == [float(i + 1) for i in range(600)]
    assert [len(body["input"]) for body in api.bodies()] == [256, 256, 88]


@pytest.mark.asyncio
async def test_api_error_is_translated_without_leaking_the_key() -> None:
    def reject(_request: httpx.Request) -> httpx.Response:
        error = {"message": f"Incorrect API key provided: {API_KEY}", "code": "invalid_api_key"}
        return httpx.Response(401, json={"error": error})

    with pytest.raises(EmbeddingProviderError) as caught:
        await _provider(reject).embed_query("hello")

    assert str(caught.value) == (
        "OpenAI embedding request failed: AuthenticationError status=401 code=invalid_api_key"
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

    with pytest.raises(EmbeddingProviderError, match="APIConnectionError"):
        await _provider(fail).embed_documents(["hello"])


def test_missing_api_key_is_a_clear_error() -> None:
    with pytest.raises(EmbeddingProviderError, match="OPENAI_API_KEY"):
        OpenAIEmbeddingProvider(api_key=SecretStr(""), model="text-embedding-3-small")


def test_repr_does_not_reveal_the_key() -> None:
    provider = _provider(FakeOpenAI())

    assert API_KEY not in repr(provider)
    assert API_KEY not in repr(vars(provider))
