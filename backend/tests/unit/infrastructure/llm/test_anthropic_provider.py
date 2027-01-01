"""What is specific to `AnthropicProvider`; `tests/contract` covers the rest."""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from app.domain.generation import LLMProviderError, LLMResponse
from app.infrastructure.llm.anthropic_provider import AnthropicProvider
from tests.contract.llm_backends import SECRET, FakeAnthropic


class RefusingAnthropic(FakeAnthropic):
    def stop_reason(self) -> str:
        return "refusal"


class ThinkingAnthropic(FakeAnthropic):
    """Thinks before it answers, and answers in two blocks."""

    def reply(self) -> dict[str, Any]:
        content = [
            {"type": "thinking", "thinking": "Hmm.", "signature": "s"},
            {"type": "text", "text": "Hello"},
            {"type": "text", "text": " there"},
        ]
        return {**super().reply(), "content": content}

    def piece(self, text: str) -> str:
        thinking = {"type": "thinking_delta", "thinking": "Hmm."}
        signature = {"type": "signature_delta", "signature": "s"}
        return (
            self.event("content_block_delta", index=0, delta=thinking)
            + self.event("content_block_delta", index=0, delta=signature)
            + super().piece(text)
        )


async def test_authenticates_with_the_api_key_and_a_pinned_api_version() -> None:
    api = FakeAnthropic()

    await api.provider().generate("hello")

    [request] = api.http_requests
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == SECRET
    # Later API versions reject `temperature` for every model.
    assert request.headers["anthropic-version"] == "2023-06-01"


@pytest.mark.parametrize(
    ("model", "takes_temperature"),
    [
        ("claude-3-7-sonnet-latest", True),
        ("claude-sonnet-4-20250514", True),
        ("claude-opus-4-5-20251101", True),
        ("claude-haiku-4-5", True),
        ("claude-sonnet-4-6", True),
        ("claude-opus-4-6", True),
        ("claude-opus-4-7", False),
        ("claude-opus-4-8", False),
        ("claude-sonnet-5", False),
        ("claude-haiku-5-5", False),
        ("claude-opus-5-6", False),
        ("claude-fable-5-2", False),
        ("claude-some-future-model", False),
    ],
)
async def test_temperature_is_only_sent_to_models_accepting_one(
    model: str, takes_temperature: bool
) -> None:
    """The others answer a request that sets it, as the config always does, with a 400."""
    api = FakeAnthropic()
    provider = api.provider(model)

    await provider.generate("hello")
    await provider.generate("hello", temperature=0)
    _ = [piece async for piece in provider.stream("hello", temperature=0)]

    bodies = [json.loads(request.content) for request in api.http_requests]
    sent = [body["temperature"] for body in bodies if "temperature" in body]
    assert sent == ([0.3, 0, 0] if takes_temperature else [])


async def test_thinking_is_not_part_of_the_answer() -> None:
    api = ThinkingAnthropic()
    api.pieces = ["Hello there"]
    provider = api.provider()
    expected = LLMResponse("Hello there", tokens_used=150)

    assert await provider.generate("hello") == expected
    assert [piece async for piece in provider.stream("hello")] == ["Hello there", expected]


async def test_a_refusal_is_an_error_even_after_some_text() -> None:
    api = RefusingAnthropic()
    api.pieces = ["Well, "]
    provider = api.provider()

    with pytest.raises(LLMProviderError, match="refused .*finish_reason=refusal"):
        await provider.generate("hello")
    with pytest.raises(LLMProviderError, match="refused .*finish_reason=refusal"):
        _ = [piece async for piece in provider.stream("hello")]


async def test_the_error_names_anthropics_error_type() -> None:
    api = FakeAnthropic()
    api.status = 400

    with pytest.raises(LLMProviderError) as caught:
        await api.provider().generate("hello")

    assert str(caught.value) == (
        "Anthropic generation request failed: BadRequestError status=400 type=overloaded_error"
    )


async def test_a_large_token_limit_works_without_streaming() -> None:
    """The SDK refuses such a request unless it was given a timeout."""
    api = FakeAnthropic()

    response = await api.provider().generate("hello", max_tokens=64_000)

    assert response.text == "ok"
    timeout = api.http_requests[0].extensions["timeout"]
    assert timeout == httpx.Timeout(600).as_dict()


def test_missing_api_key_is_a_clear_error() -> None:
    with pytest.raises(LLMProviderError, match="ANTHROPIC_API_KEY"):
        AnthropicProvider(SecretStr(""), "claude-haiku-4-5", 0, 1)
