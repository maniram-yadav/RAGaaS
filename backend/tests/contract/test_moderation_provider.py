"""The contract of `IModerationProvider`, for every provider over a fake of its API.

Another provider is one more `FakeModerationApi` and one more subclass of the contract.
"""

from __future__ import annotations

import asyncio
import traceback
from abc import ABC, abstractmethod
from typing import Any, ClassVar

import httpx
import pytest
from pydantic import SecretStr

from app.domain.safety import IModerationProvider, ModerationProviderError, ModerationResult
from app.infrastructure.moderation.openai_provider import OpenAIModerationProvider
from tests.contract.framework import Contract

#: Quoted by every error of a fake API, as real ones quote keys and input.
SECRET = "sk-test-very-secret"
TEXT = "Some text nobody else should see"


class FakeModerationApi(ABC):
    """Finds the categories in `found`, by the provider's own names."""

    #: Two categories that the provider knows.
    categories: ClassVar[tuple[str, str]]

    def __init__(self) -> None:
        self.found: tuple[str, ...] = ()
        self.status = 200
        self.unreachable = False
        self.hangs = False
        #: Sent instead of a proper answer.
        self.garbage: str | None = None

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.hangs:
            await asyncio.Event().wait()
        if self.unreachable:
            raise httpx.ConnectError(f"refused {SECRET} {TEXT}", request=request)
        if self.status != 200:
            return httpx.Response(self.status, json=self.error(f"refused {SECRET} {TEXT}"))
        if self.garbage is not None:
            headers = {"content-type": "application/json"}
            return httpx.Response(200, text=self.garbage, headers=headers)
        return httpx.Response(200, json=self.reply())

    @abstractmethod
    def provider(self) -> IModerationProvider:
        """One that gives up quickly."""

    @abstractmethod
    def reply(self) -> dict[str, Any]: ...

    @abstractmethod
    def error(self, message: str) -> dict[str, Any]: ...


class FakeOpenAI(FakeModerationApi):
    categories = ("violence", "hate/threatening")

    def provider(self) -> IModerationProvider:
        client = httpx.AsyncClient(transport=httpx.MockTransport(self))
        return OpenAIModerationProvider(SecretStr(SECRET), client, total_timeout=0.5)

    def reply(self) -> dict[str, Any]:
        result = {
            "flagged": bool(self.found),
            "categories": {name: name in self.found for name in self.categories},
            "category_scores": dict.fromkeys(self.categories, 0.5),
        }
        return {"id": "modr-1", "model": "omni-moderation-latest", "results": [result]}

    def error(self, message: str) -> dict[str, Any]:
        return {"error": {"message": message, "code": "some_code"}}


class ModerationProviderContract(Contract):
    interface = IModerationProvider
    api_class: ClassVar[type[FakeModerationApi]]

    @pytest.fixture
    def api(self) -> FakeModerationApi:
        return self.api_class()

    @pytest.fixture
    def subject(self, api: FakeModerationApi) -> IModerationProvider:
        return api.provider()

    @pytest.fixture(autouse=True)
    def _retry_immediately(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(
            "openai._base_client.BaseClient._calculate_retry_timeout", lambda *_, **__: 0
        )

    async def test_allowed_text(self, subject: IModerationProvider) -> None:
        result = await subject.check(TEXT)

        assert result == ModerationResult()
        assert not result.blocked

    async def test_disallowed_text_is_blocked_with_every_category(
        self, api: FakeModerationApi, subject: IModerationProvider
    ) -> None:
        api.found = api.categories

        result = await subject.check(TEXT)

        assert result.blocked
        assert set(result.blocked_categories) == set(api.categories)

    @pytest.mark.parametrize("status", [None, 400, 401, 429, 500])
    async def test_failures_are_errors_of_the_interface_that_leak_nothing(
        self, api: FakeModerationApi, subject: IModerationProvider, status: int | None
    ) -> None:
        if status is None:
            api.unreachable = True
        else:
            api.status = status

        with pytest.raises(ModerationProviderError) as caught:
            await subject.check(TEXT)

        logged = "".join(traceback.format_exception(caught.value))
        assert SECRET not in logged
        assert TEXT not in logged

    @pytest.mark.parametrize("answer", ["", "{}", "[]", "null", "text"])
    async def test_an_answer_that_makes_no_sense_is_never_an_approval(
        self, api: FakeModerationApi, subject: IModerationProvider, answer: str
    ) -> None:
        api.garbage = answer

        with pytest.raises(ModerationProviderError):
            await subject.check(TEXT)

    async def test_a_check_ends_even_if_there_is_no_answer(
        self, api: FakeModerationApi, subject: IModerationProvider
    ) -> None:
        api.hangs = True

        async with asyncio.timeout(10):
            with pytest.raises(ModerationProviderError):
                await subject.check(TEXT)


class TestOpenAIModerationProvider(ModerationProviderContract):
    implementation = OpenAIModerationProvider
    api_class = FakeOpenAI
