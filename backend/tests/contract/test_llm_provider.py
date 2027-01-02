"""The contract of `ILLMProvider`: `generate` and `stream`."""

from __future__ import annotations

import traceback
from collections.abc import Callable

import pytest
from markdown_it import MarkdownIt

from app.domain.billing.metering import MeteredLLMProvider
from app.domain.generation import (
    ILLMProvider,
    LLMProviderError,
    LLMResponse,
    MarkdownOutputParser,
)
from app.infrastructure.llm.anthropic_provider import AnthropicProvider
from app.infrastructure.llm.azure_openai_provider import AzureOpenAIProvider
from app.infrastructure.llm.ollama_provider import OllamaProvider
from app.infrastructure.llm.openai_provider import OpenAIProvider
from tests.contract.framework import Contract
from tests.contract.llm_backends import (
    MAX_TOKENS,
    MODEL,
    OUTPUT_TOKENS,
    PROMPT_TOKENS,
    SECRET,
    TEMPERATURE,
    Ending,
    FakeAnthropic,
    FakeAzureOpenAI,
    FakeLLMApi,
    FakeMeteredOpenAI,
    FakeOllama,
    FakeOpenAI,
    SentRequest,
)

TOTAL_TOKENS = PROMPT_TOKENS + OUTPUT_TOKENS
PROMPT = "Use the sources.\n\n[1] Größe {x}\n\nQuestion: What is RAG? 数据"
MARKDOWN = [
    "# Title\n\n",
    "- item **bold**\n- größe 数据 \U0001f600\n\n",
    "| a | b |\n| --- | --- |\n| 1 | 2 |\n\n",
    "```python\nif x:\n    y = '<&>'\n```\n",
]


async def _generate(provider: ILLMProvider, **params: float) -> LLMResponse:
    return await provider.generate(PROMPT, **params)


async def _stream(provider: ILLMProvider, **params: float) -> LLMResponse:
    *pieces, response = [piece async for piece in provider.stream(PROMPT, **params)]
    assert isinstance(response, LLMResponse)
    assert all(isinstance(piece, str) and piece for piece in pieces)
    assert "".join(pieces) == response.text
    return response


both_methods = pytest.mark.parametrize("call", [_generate, _stream], ids=["generate", "stream"])
Call = Callable[..., "object"]


class LLMProviderContract(Contract):
    interface = ILLMProvider
    api_class: type[FakeLLMApi]

    @pytest.fixture
    def api(self) -> FakeLLMApi:
        return self.api_class()

    @pytest.fixture
    def subject(self, api: FakeLLMApi) -> ILLMProvider:
        return api.provider()

    @pytest.fixture(autouse=True)
    def _retry_immediately(self, monkeypatch: pytest.MonkeyPatch) -> None:
        for sdk in ("openai", "anthropic"):
            monkeypatch.setattr(
                f"{sdk}._base_client.BaseClient._calculate_retry_timeout", lambda *_, **__: 0
            )

    @both_methods
    async def test_returns_markdown_exactly_as_the_model_wrote_it(
        self, api: FakeLLMApi, call: Call
    ) -> None:
        api.pieces = MARKDOWN

        response = await call(api.provider())

        assert response == LLMResponse("".join(MARKDOWN), tokens_used=TOTAL_TOKENS)
        parsed = MarkdownOutputParser().parse(response.text)
        assert parsed == "".join(MARKDOWN).rstrip()
        types = {token.type for token in MarkdownIt().enable("table").parse(parsed)}
        assert {"heading_open", "bullet_list_open", "table_open", "fence"} <= types

    @both_methods
    async def test_sends_the_prompt_with_the_configured_params(
        self, api: FakeLLMApi, call: Call
    ) -> None:
        await call(api.provider())

        assert api.requests == [SentRequest(PROMPT, MODEL, TEMPERATURE, MAX_TOKENS)]

    @both_methods
    async def test_params_override_the_configured_ones_for_one_call(
        self, api: FakeLLMApi, call: Call
    ) -> None:
        """Temperature 0 is a real value, not "unset"."""
        provider = api.provider()

        await call(provider, temperature=0, max_tokens=10)
        await call(provider, temperature=0.9)
        await call(provider, max_tokens=20)
        await call(provider)

        assert [(r.temperature, r.max_tokens) for r in api.requests] == [
            (0, 10),
            (0.9, MAX_TOKENS),
            (TEMPERATURE, 20),
            (TEMPERATURE, MAX_TOKENS),
        ]

    @both_methods
    async def test_unknown_params_are_refused(self, api: FakeLLMApi, call: Call) -> None:
        with pytest.raises(TypeError):
            await call(api.provider(), top_p=0.5)
        assert api.http_requests == []

    @both_methods
    async def test_a_response_cut_short_by_the_token_limit_is_returned(
        self, api: FakeLLMApi, call: Call
    ) -> None:
        api.pieces, api.ending = ["Half an ans"], Ending.TOKEN_LIMIT

        assert (await call(api.provider())).text == "Half an ans"

    @both_methods
    @pytest.mark.parametrize("text", ["", " \n"])
    async def test_a_response_without_text_is_an_error(
        self, api: FakeLLMApi, call: Call, text: str
    ) -> None:
        api.pieces = [text]

        with pytest.raises(LLMProviderError, match="no text"):
            await call(api.provider())

    @both_methods
    @pytest.mark.parametrize("status", [400, 401, 404, 429, 500])
    async def test_a_rejected_request_is_translated_without_leaking_anything(
        self, api: FakeLLMApi, call: Call, status: int
    ) -> None:
        api.status = status

        with pytest.raises(LLMProviderError, match=f"status={status}") as caught:
            await call(api.provider())

        _assert_leaks_nothing(caught.value)

    @both_methods
    async def test_an_unreachable_service_is_translated(self, api: FakeLLMApi, call: Call) -> None:
        api.unreachable = True

        with pytest.raises(LLMProviderError, match="Connect") as caught:
            await call(api.provider())

        _assert_leaks_nothing(caught.value)

    async def test_streams_piece_by_piece(self, api: FakeLLMApi) -> None:
        api.pieces = ["a", "", "b", "c"]
        stream = api.provider().stream(PROMPT)

        assert await anext(stream) == "a"
        [body] = api.bodies
        assert body.sent == 1
        assert [piece async for piece in stream] == ["b", "c", LLMResponse("abc", TOTAL_TOKENS)]
        assert body.closed

    async def test_closing_the_stream_stops_the_request(self, api: FakeLLMApi) -> None:
        api.pieces = ["a", "b"]
        stream = api.provider().stream(PROMPT)
        await anext(stream)
        [body] = api.bodies
        assert not body.closed

        await stream.aclose()

        assert body.closed
        assert body.sent == 1

    @pytest.mark.parametrize("ending", [Ending.CUT_OFF, Ending.ERROR, Ending.CONNECTION_LOST])
    async def test_a_stream_that_breaks_off_yields_no_response(
        self, api: FakeLLMApi, ending: Ending
    ) -> None:
        api.pieces, api.ending = ["Half an ans"], ending
        pieces = []

        with pytest.raises(LLMProviderError) as caught:
            async for piece in api.provider().stream(PROMPT):
                pieces.append(piece)

        assert pieces == ["Half an ans"]
        _assert_leaks_nothing(caught.value)
        assert api.bodies[0].closed

    def test_repr_does_not_reveal_the_key(self, api: FakeLLMApi) -> None:
        provider = api.provider()

        assert SECRET not in repr(provider)
        assert SECRET not in repr(vars(provider))


def _assert_leaks_nothing(error: LLMProviderError) -> None:
    assert error.__context__ is None
    logged = "".join(traceback.format_exception(error))
    assert SECRET not in logged
    assert "What is RAG?" not in logged


class TestOpenAIProvider(LLMProviderContract):
    implementation = OpenAIProvider
    api_class = FakeOpenAI


class TestAzureOpenAIProvider(LLMProviderContract):
    implementation = AzureOpenAIProvider
    api_class = FakeAzureOpenAI


class TestAnthropicProvider(LLMProviderContract):
    implementation = AnthropicProvider
    api_class = FakeAnthropic


class TestOllamaProvider(LLMProviderContract):
    implementation = OllamaProvider
    api_class = FakeOllama


class TestMeteredLLMProvider(LLMProviderContract):
    """The decorator must not change what the provider inside of it does."""

    implementation = MeteredLLMProvider
    api_class = FakeMeteredOpenAI
