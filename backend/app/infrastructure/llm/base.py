"""What the `ILLMProvider` implementations have in common.

`BaseLLMProvider` is the Template Method holding the parts of the contract that
don't depend on the vendor: parameter defaults, error translation, and which
responses are complete. A provider only makes the requests and reads the replies.
"""

from __future__ import annotations

from abc import abstractmethod
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any, ClassVar

from app.domain.generation.errors import LLMProviderError
from app.domain.generation.llm import ILLMProvider, LLMResponse


@dataclass(frozen=True, slots=True)
class Part:
    """A whole reply, or one event of a streamed one."""

    text: str = ""
    #: Total of the call so far, as reported by the vendor.
    tokens_used: int | None = None
    #: The vendor's name for why generation ended; `None` until it has.
    finish_reason: str | None = None


class BaseLLMProvider(ILLMProvider):
    """Implements the vendor-independent part of `ILLMProvider`."""

    #: Name used in error messages.
    _vendor: ClassVar[str]
    #: What the vendor's SDK raises when a request fails.
    _vendor_errors: ClassVar[tuple[type[Exception], ...]]
    #: Finish reasons that make any text already generated unusable.
    _refusals: ClassVar[frozenset[str]] = frozenset()

    def __init__(self, model: str, temperature: float, max_tokens: int) -> None:
        self._model = model
        self._temperature = temperature
        self._max_tokens = max_tokens

    @property
    def model(self) -> str:
        """The configured model name."""
        return self._model

    async def generate(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        try:
            reply = await self._request(prompt, *self._params(temperature, max_tokens))
        except self._vendor_errors as exc:
            reason = self._describe(exc)
        else:
            return self._response(reply.text, reply.tokens_used, reply.finish_reason)
        # The vendor's own message is dropped because it can quote the prompt or
        # part of the API key. Raising outside the `except` block keeps the
        # original exception out of `__context__`, so it can't reach a logged
        # traceback either.
        raise self._failure(reason)

    async def stream(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncGenerator[str | LLMResponse, None]:
        text = ""
        tokens_used: int | None = None
        finish_reason: str | None = None
        reason: str | None = None
        try:
            params = self._params(temperature, max_tokens)
            async with aclosing(self._request_stream(prompt, *params)) as parts:
                async for part in parts:
                    if part.tokens_used is not None:
                        tokens_used = part.tokens_used
                    finish_reason = part.finish_reason or finish_reason
                    if part.text:
                        text += part.text
                        yield part.text
        except self._vendor_errors as exc:
            reason = self._describe(exc)
        if reason is not None:
            raise self._failure(reason)
        yield self._response(text, tokens_used, finish_reason)

    @abstractmethod
    async def _request(self, prompt: str, temperature: float, max_tokens: int) -> Part:
        """Return the whole reply. May raise `_vendor_errors`."""

    @abstractmethod
    def _request_stream(
        self, prompt: str, temperature: float, max_tokens: int
    ) -> AsyncGenerator[Part, None]:
        """Yield the reply as it arrives. May raise `_vendor_errors`.

        Closing the generator must close the HTTP response. The `astream` methods
        of LangChain's chat models leave it open until garbage collection, so
        implementations use the SDK client inside the chat model instead.
        """

    @abstractmethod
    def _describe(self, exc: Any) -> str:
        """Describe one of `_vendor_errors` without quoting its message."""

    def _params(self, temperature: float | None, max_tokens: int | None) -> tuple[float, int]:
        return (
            self._temperature if temperature is None else temperature,
            self._max_tokens if max_tokens is None else max_tokens,
        )

    def _response(
        self, text: str, tokens_used: int | None, finish_reason: str | None
    ) -> LLMResponse:
        """Return the response, unless the reply was not a complete one."""
        if finish_reason is None:
            # The connection was closed early, so the text may be cut off anywhere.
            raise LLMProviderError(
                f"{self._vendor} ended the stream before the response was complete"
            )
        if finish_reason in self._refusals:
            raise LLMProviderError(
                f"{self._vendor} refused to answer (finish_reason={finish_reason})"
            )
        if not text.strip():
            # E.g. the content filter, or a limit hit before any output.
            raise LLMProviderError(
                f"{self._vendor} returned no text (finish_reason={finish_reason})"
            )
        return LLMResponse(text, tokens_used)

    def _failure(self, reason: str) -> LLMProviderError:
        return LLMProviderError(f"{self._vendor} generation request failed: {reason}")


def content_text(content: str | list[Any]) -> str:
    """The text of a LangChain message, without blocks such as the model's thinking."""
    if isinstance(content, str):
        return content
    return "".join(
        block if isinstance(block, str) else block["text"]
        for block in content
        if isinstance(block, str) or block.get("type") == "text"
    )
