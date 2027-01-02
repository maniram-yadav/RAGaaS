"""Counting the tokens of LLM calls, and the quota's place in the pipeline (STORY-056)."""

from __future__ import annotations

import asyncio
from contextlib import aclosing
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.domain.billing import (
    MeteredLLMProvider,
    QuotaCheckError,
    QuotaExceededError,
    QuotaService,
    TokenQuotaHandler,
)
from app.domain.generation import ILLMProvider, LLMProviderError, LLMResponse
from app.domain.safety import MessageContext
from tests.fakes import StreamingLLM


class Recorder:
    def __init__(self) -> None:
        self.tokens: list[int] = []

    async def __call__(self, tokens: int) -> None:
        self.tokens.append(tokens)


@pytest.fixture
def recorder() -> Recorder:
    return Recorder()


def _generating(**kwargs: object) -> AsyncMock:
    llm = AsyncMock(spec=ILLMProvider)
    llm.generate.configure_mock(**kwargs)
    return llm


async def test_a_call_is_passed_on_and_its_tokens_counted(recorder: Recorder) -> None:
    response = LLMResponse("Yes", tokens_used=42)
    llm = _generating(return_value=response)

    assert await MeteredLLMProvider(llm, recorder).generate("Q", max_tokens=5) is response

    llm.generate.assert_awaited_once_with("Q", temperature=None, max_tokens=5)
    assert recorder.tokens == [42]


async def test_unreported_tokens_are_estimated(recorder: Recorder) -> None:
    llm = _generating(return_value=LLMResponse("y" * 9))

    await MeteredLLMProvider(llm, recorder).generate("q" * 40)

    assert recorder.tokens == [13]


async def test_a_failed_call_is_not_counted(recorder: Recorder) -> None:
    llm = _generating(side_effect=LLMProviderError("down"))

    with pytest.raises(LLMProviderError):
        await MeteredLLMProvider(llm, recorder).generate("Q")

    assert recorder.tokens == []


async def test_a_call_that_times_out_is_counted(recorder: Recorder) -> None:
    async def hang(*_args: object, **_kwargs: object) -> LLMResponse:
        await asyncio.sleep(60)
        raise AssertionError

    provider = MeteredLLMProvider(_generating(side_effect=hang), recorder)

    with pytest.raises(TimeoutError):
        await asyncio.wait_for(provider.generate("q" * 40), 0.01)
    await asyncio.sleep(0)

    assert recorder.tokens == [10]


async def test_a_stream_is_passed_on_and_counted_once(recorder: Recorder) -> None:
    llm = StreamingLLM("a", "b", tokens_used=150)

    pieces = [piece async for piece in MeteredLLMProvider(llm, recorder).stream("Q")]

    assert pieces == ["a", "b", LLMResponse("ab", 150)]
    assert recorder.tokens == [150]


async def test_closing_a_stream_early_stops_it_and_counts_what_was_used(
    recorder: Recorder,
) -> None:
    """Otherwise everything would be free for a client that hangs up before the end."""
    llm = StreamingLLM("a" * 20, "b" * 20)

    async with aclosing(MeteredLLMProvider(llm, recorder).stream("q" * 40)) as pieces:
        await anext(pieces)
    await asyncio.sleep(0)

    assert llm.stopped.is_set() and not llm.completed
    assert recorder.tokens == [15]


@pytest.mark.parametrize(("pieces", "counted"), [((), []), (("a" * 8,), [3])])
async def test_a_failing_stream_counts_only_if_there_was_text(
    recorder: Recorder, pieces: tuple[str, ...], counted: list[int]
) -> None:
    llm = StreamingLLM(*pieces, LLMProviderError("down"))

    with pytest.raises(LLMProviderError):
        async for _ in MeteredLLMProvider(llm, recorder).stream("qqqq"):
            pass
    await asyncio.sleep(0)

    assert recorder.tokens == counted


async def test_the_handler_rejects_with_the_reason() -> None:
    quotas = AsyncMock(spec=QuotaService)
    handler = TokenQuotaHandler(quotas)
    context = MessageContext("org-1", uuid4(), "Hello")

    assert (await handler.handle(context)).rejection is None
    quotas.check_tokens.assert_awaited_once_with("org-1")

    quotas.check_tokens.side_effect = QuotaExceededError("Upgrade your plan.")
    rejection = (await handler.handle(context)).rejection
    assert rejection is not None
    assert (rejection.code, rejection.message) == ("quota_exceeded", "Upgrade your plan.")


async def test_the_handler_lets_nothing_pass_if_the_check_fails() -> None:
    quotas = AsyncMock(spec=QuotaService)
    quotas.check_tokens.side_effect = QuotaCheckError("down")

    with pytest.raises(QuotaCheckError):
        await TokenQuotaHandler(quotas).handle(MessageContext("org-1", uuid4(), "Hello"))
