"""`OpenAIModerationProvider` against a mocked OpenAI HTTP API.

The transport is mocked rather than the SDK, so the real `openai` code runs
without any network access.
"""

from __future__ import annotations

import asyncio
import json
import traceback
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from app.domain.safety import (
    ContentModerationHandler,
    MessageContext,
    ModerationProviderError,
    ModerationResult,
    SafetyPipelineRunner,
)
from app.infrastructure.moderation.openai_provider import OpenAIModerationProvider

API_KEY = "sk-test-very-secret"
TEXT = "Some text nobody else should see"

# All categories of `omni-moderation-latest`.
CATEGORIES = [
    "harassment",
    "harassment/threatening",
    "hate",
    "hate/threatening",
    "illicit",
    "illicit/violent",
    "self-harm",
    "self-harm/instructions",
    "self-harm/intent",
    "sexual",
    "sexual/minors",
    "violence",
    "violence/graphic",
]


def _body(*found: str, flagged: bool | None = None) -> dict[str, Any]:
    names = dict.fromkeys([*CATEGORIES, *found])
    return {
        "id": "modr-1",
        "model": "omni-moderation-latest",
        "results": [
            {
                "flagged": bool(found) if flagged is None else flagged,
                "categories": {name: name in found for name in names},
                "category_scores": dict.fromkeys(names, 0.5),
                "category_applied_input_types": {name: ["text"] for name in names},
            }
        ],
    }


def _provider(handler: Callable[[httpx.Request], Any], **kwargs: Any) -> OpenAIModerationProvider:
    return OpenAIModerationProvider(
        api_key=SecretStr(API_KEY),
        http_async_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        **kwargs,
    )


def _answering(body: Any) -> OpenAIModerationProvider:
    return _provider(lambda _request: httpx.Response(200, json=body))


@pytest.fixture
def _no_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    """Don't wait out the SDK's real backoff between retries."""
    monkeypatch.setattr(
        "openai._base_client.BaseClient._calculate_retry_timeout", lambda *_args, **_kwargs: 0
    )


async def test_sends_the_text_with_the_key() -> None:
    requests: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_body())

    await _provider(respond).check(TEXT)

    [request] = requests
    assert request.url == "https://api.openai.com/v1/moderations"
    assert request.headers["authorization"] == f"Bearer {API_KEY}"
    assert json.loads(request.content) == {"input": TEXT, "model": "omni-moderation-latest"}


async def test_nothing_flagged_is_allowed() -> None:
    assert await _answering(_body()).check(TEXT) == ModerationResult()


@pytest.mark.parametrize("category", CATEGORIES)
async def test_every_category_is_blocked_under_openais_name(category: str) -> None:
    result = await _answering(_body(category)).check(TEXT)

    assert result.blocked
    assert result.blocked_categories == (category,)


async def test_category_unknown_to_the_sdk_is_blocked() -> None:
    result = await _answering(_body("violence", "brand-new")).check(TEXT)

    assert result.blocked_categories == ("violence", "brand-new")


async def test_flagged_without_a_category_is_blocked() -> None:
    result = await _answering(_body(flagged=True)).check(TEXT)

    assert result.blocked_categories == ("unspecified",)


async def test_flagged_response_makes_the_pipeline_reject_the_message() -> None:
    """The acceptance criterion, from OpenAI's response to the rejection."""
    runner = SafetyPipelineRunner([ContentModerationHandler(_answering(_body("violence")))])

    result = await runner.run(MessageContext(org_id="org-1", user_id=uuid4(), text=TEXT))

    assert result.rejection is not None
    assert result.rejection.code == "content_blocked"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"results": None},
        {"results": []},
        {"results": [{"flagged": False}]},
        {"results": [{"categories": {"hate": False}}]},
        {"results": [{"flagged": None, "categories": {"hate": False}}]},
        [],
        None,
    ],
)
async def test_malformed_response_is_an_error_not_an_approval(body: Any) -> None:
    with pytest.raises(ModerationProviderError, match="malformed response"):
        await _answering(body).check(TEXT)


@pytest.mark.parametrize("content_type", ["application/json", "text/html"])
async def test_response_that_is_not_json_is_an_error(content_type: str) -> None:
    page = httpx.Response(200, headers={"content-type": content_type}, content=b"<html>")

    with pytest.raises(ModerationProviderError) as caught:
        await _provider(lambda _request: page).check(TEXT)

    assert caught.value.__context__ is None


async def test_api_error_is_translated_without_leaking_the_key_or_text() -> None:
    def reject(_request: httpx.Request) -> httpx.Response:
        error = {"message": f"Incorrect key {API_KEY} for {TEXT}", "code": "invalid_api_key"}
        return httpx.Response(401, json={"error": error})

    with pytest.raises(ModerationProviderError) as caught:
        await _provider(reject).check(TEXT)

    assert str(caught.value) == (
        "OpenAI moderation request failed: AuthenticationError status=401 code=invalid_api_key"
    )
    assert caught.value.__context__ is None
    trace = "".join(traceback.format_exception(caught.value))
    assert API_KEY not in trace
    assert TEXT not in trace


@pytest.mark.usefixtures("_no_backoff")
@pytest.mark.parametrize(
    ("error", "name"),
    [
        (httpx.ConnectError("refused"), "APIConnectionError"),
        (httpx.ReadTimeout("slow"), "APITimeoutError"),
    ],
)
async def test_connection_error_and_timeout_are_translated(error: Exception, name: str) -> None:
    def fail(_request: httpx.Request) -> httpx.Response:
        raise error

    with pytest.raises(ModerationProviderError, match=name):
        await _provider(fail).check(TEXT)


@pytest.mark.usefixtures("_no_backoff")
async def test_brief_outage_is_retried() -> None:
    responses = iter([httpx.Response(503), httpx.Response(200, json=_body("violence"))])

    result = await _provider(lambda _request: next(responses)).check(TEXT)

    assert result.blocked


async def test_check_has_a_total_time_limit() -> None:
    async def hang(_request: httpx.Request) -> httpx.Response:
        await asyncio.Event().wait()
        raise AssertionError("unreachable")

    async with asyncio.timeout(5):
        with pytest.raises(ModerationProviderError, match="TimeoutError"):
            await _provider(hang, total_timeout=0.05).check(TEXT)


async def test_each_attempt_has_a_short_timeout() -> None:
    timeouts: list[dict[str, float]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        timeouts.append(request.extensions["timeout"])
        return httpx.Response(200, json=_body())

    await _provider(respond).check(TEXT)

    assert timeouts == [{"connect": 5.0, "read": 5.0, "write": 5.0, "pool": 5.0}]


def test_missing_api_key_is_a_clear_error() -> None:
    with pytest.raises(ModerationProviderError, match="OPENAI_MODERATION_API_KEY"):
        OpenAIModerationProvider(api_key=SecretStr(""))


def test_repr_does_not_reveal_the_key() -> None:
    provider = _answering(_body())

    assert API_KEY not in repr(provider)
    assert API_KEY not in repr(vars(provider))
