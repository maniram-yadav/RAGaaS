"""The token quota in chat: a check in the safety pipeline, and counting at the LLM."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator, Awaitable, Callable
from contextlib import aclosing

from app.domain.billing.errors import QuotaExceededError
from app.domain.billing.quotas import QuotaService
from app.domain.generation import ILLMProvider, LLMProviderError, LLMResponse
from app.domain.safety import MessageContext, PipelineHandler, Rejection

#: The stable name of this refusal in responses.
QUOTA_EXCEEDED = "quota_exceeded"

#: A usual ratio for English. Only used if the provider doesn't report the tokens.
_BYTES_PER_TOKEN = 4

#: Keeps the tasks of `MeteredLLMProvider` from being garbage collected.
_recordings: set[asyncio.Task[None]] = set()


class TokenQuotaHandler(PipelineHandler):
    """Rejects a message if its org has no tokens left this month.

    Belongs before the first handler that asks the LLM.
    """

    def __init__(self, quotas: QuotaService) -> None:
        """Set the service that knows the quotas."""
        self._quotas = quotas

    async def handle(self, context: MessageContext) -> MessageContext:
        """Reject the message with `quota_exceeded` if the quota is used up.

        A `QuotaCheckError` is passed on, which stops the message.
        """
        try:
            await self._quotas.check_tokens(context.org_id)
        except QuotaExceededError as exc:
            context.rejection = Rejection(QUOTA_EXCEEDED, str(exc))
        return context


class MeteredLLMProvider(ILLMProvider):
    """Reports the tokens of every call to another provider (Decorator).

    So calls that prepare an answer count too, such as choosing columns. The tokens are
    estimated if the provider doesn't report them, which includes calls that are stopped
    early: the vendor bills those as well. Calls that fail without any text are not counted.
    """

    def __init__(
        self, provider: ILLMProvider, add_tokens: Callable[[int], Awaitable[None]]
    ) -> None:
        """Create the provider.

        Args:
            provider: The one that does the work.
            add_tokens: Called with the tokens of each call. Must not raise.
        """
        self._provider = provider
        self._add_tokens = add_tokens

    async def generate(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """See `ILLMProvider.generate`."""
        try:
            response = await self._provider.generate(
                prompt, temperature=temperature, max_tokens=max_tokens
            )
        except asyncio.CancelledError:
            self._record(_estimate(prompt))
            raise
        await asyncio.shield(self._record(_tokens(response, prompt)))
        return response

    async def stream(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncGenerator[str | LLMResponse, None]:
        """See `ILLMProvider.stream`."""
        text = ""
        uncounted = True
        try:
            async with aclosing(
                self._provider.stream(prompt, temperature=temperature, max_tokens=max_tokens)
            ) as pieces:
                async for piece in pieces:
                    if isinstance(piece, LLMResponse):
                        uncounted = False
                        await asyncio.shield(self._record(_tokens(piece, prompt)))
                    else:
                        text += piece
                    yield piece
        except LLMProviderError:
            uncounted = uncounted and bool(text)
            raise
        finally:
            if uncounted:
                # Not awaited: after a disconnect, every await here is cancelled.
                self._record(_estimate(prompt + text))

    def _record(self, tokens: int) -> asyncio.Task[None]:
        """Report the tokens in a task of its own, which a disconnect doesn't cancel."""
        task = asyncio.ensure_future(self._add(tokens))
        _recordings.add(task)
        task.add_done_callback(_recordings.discard)
        return task

    async def _add(self, tokens: int) -> None:
        await self._add_tokens(tokens)


def _tokens(response: LLMResponse, prompt: str) -> int:
    if response.tokens_used is not None:
        return response.tokens_used
    return _estimate(prompt + response.text)


def _estimate(text: str) -> int:
    return -(-len(text.encode("utf-8", "replace")) // _BYTES_PER_TOKEN)
