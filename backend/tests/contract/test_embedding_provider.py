"""The contract of `IEmbeddingProvider`, for every provider over a fake of its API.

Another provider is one more `FakeEmbeddingApi` and one more subclass of the contract.
"""

from __future__ import annotations

import json
import traceback
from abc import ABC, abstractmethod
from typing import Any, ClassVar

import httpx
import pytest
from pydantic import SecretStr

from app.domain.processing import EmbeddingProviderError, IEmbeddingProvider
from app.infrastructure.embeddings.openai_provider import OpenAIEmbeddingProvider
from tests.contract.framework import Contract

#: Quoted by every error of a fake API, as real ones quote keys and input.
SECRET = "sk-test-very-secret"
TEXT = "Some text nobody else should see"


class FakeEmbeddingApi(ABC):
    """Embeds a text as `[its length, 0.5]`."""

    def __init__(self) -> None:
        self.status = 200
        self.unreachable = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.unreachable:
            raise httpx.ConnectError(f"refused {SECRET} {TEXT}", request=request)
        if self.status != 200:
            return httpx.Response(self.status, json=self.error(f"refused {SECRET} {TEXT}"))
        return httpx.Response(200, json=self.reply(json.loads(request.content)))

    @abstractmethod
    def provider(self) -> IEmbeddingProvider: ...

    @abstractmethod
    def reply(self, sent: dict[str, Any]) -> dict[str, Any]: ...

    @abstractmethod
    def error(self, message: str) -> dict[str, Any]: ...


class FakeOpenAI(FakeEmbeddingApi):
    def provider(self) -> IEmbeddingProvider:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self))
        return OpenAIEmbeddingProvider(SecretStr(SECRET), "text-embedding-3-small", client)

    def reply(self, sent: dict[str, Any]) -> dict[str, Any]:
        data = [
            {"object": "embedding", "index": index, "embedding": [float(len(text)), 0.5]}
            for index, text in enumerate(sent["input"])
        ]
        usage = {"prompt_tokens": 1, "total_tokens": 1}
        return {"object": "list", "model": sent["model"], "data": data, "usage": usage}

    def error(self, message: str) -> dict[str, Any]:
        return {"error": {"message": message, "code": "some_code"}}


class EmbeddingProviderContract(Contract):
    interface = IEmbeddingProvider
    api_class: ClassVar[type[FakeEmbeddingApi]]

    @pytest.fixture
    def api(self) -> FakeEmbeddingApi:
        return self.api_class()

    @pytest.fixture
    def subject(self, api: FakeEmbeddingApi) -> IEmbeddingProvider:
        return api.provider()

    @pytest.fixture(autouse=True)
    def _retry_immediately(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            "openai._base_client.BaseClient._calculate_retry_timeout", lambda *_, **__: 0
        )

    async def test_every_text_gets_its_vector_in_order(self, subject: IEmbeddingProvider) -> None:
        vectors = await subject.embed_documents(["a", "bbb", "cc", "a"])

        assert vectors == [[1.0, 0.5], [3.0, 0.5], [2.0, 0.5], [1.0, 0.5]]

    async def test_more_texts_than_fit_into_a_request(self, subject: IEmbeddingProvider) -> None:
        vectors = await subject.embed_documents(["x" * (n + 1) for n in range(3000)])

        assert [vector[0] for vector in vectors] == [float(n + 1) for n in range(3000)]

    async def test_no_texts_have_no_vectors(self, subject: IEmbeddingProvider) -> None:
        assert await subject.embed_documents([]) == []

    async def test_a_query_gets_a_single_vector(self, subject: IEmbeddingProvider) -> None:
        assert await subject.embed_query("hello") == [5.0, 0.5]

    @pytest.mark.parametrize("status", [None, 400, 401, 429, 500])
    async def test_failures_are_errors_of_the_interface_that_leak_nothing(
        self, api: FakeEmbeddingApi, subject: IEmbeddingProvider, status: int | None
    ) -> None:
        if status is None:
            api.unreachable = True
        else:
            api.status = status

        for call in (subject.embed_documents([TEXT]), subject.embed_query(TEXT)):
            with pytest.raises(EmbeddingProviderError) as caught:
                await call
            logged = "".join(traceback.format_exception(caught.value))
            assert SECRET not in logged
            assert TEXT not in logged


class TestOpenAIEmbeddingProvider(EmbeddingProviderContract):
    implementation = OpenAIEmbeddingProvider
    api_class = FakeOpenAI
