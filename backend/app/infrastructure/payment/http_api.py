"""Requests to the JSON API of a payment provider, for providers used without an SDK."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from typing import Any, TypeVar
from uuid import UUID

import httpx

from app.domain.billing.errors import PaymentProviderError

#: Seconds for one attempt, as the user is waiting.
_ATTEMPT_TIMEOUT = 15.0
_ATTEMPTS = 3
#: Seconds before the second attempt, doubled before the third.
_RETRY_DELAY = 0.5
_TEMPORARY = frozenset({429, 500, 502, 503, 504})

#: What reading an answer of an unexpected shape raises. The last one is a superclass of
#: what `Decimal` raises.
MALFORMED = (AttributeError, IndexError, KeyError, TypeError, ValueError, ArithmeticError)

#: Error codes look like this. Anything else could be a sentence that quotes what was sent.
_CODE = re.compile(r"[\w.-]{1,64}", re.ASCII)

_T = TypeVar("_T")


class RequestRefusedError(PaymentProviderError):
    """The provider understood the request and refused it, so sending it again won't help."""

    def __init__(self, message: str, status: int) -> None:
        self.status = status
        super().__init__(message)


class HttpApi:
    """Sends requests, repeats them if they fail for a moment, and hides vendors' errors."""

    def __init__(
        self,
        vendor: str,
        base_url: str,
        error_code: Callable[[Any], object],
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        """Create the client.

        Args:
            vendor: The name for error messages.
            base_url: Scheme and host of the API.
            error_code: Gets the code out of the body of an error.
            transport: Custom transport (used by tests to stay offline).
        """
        self._vendor = vendor
        self._base_url = base_url
        self._error_code = error_code
        self._transport = transport

    async def request(
        self, method: str, path: str, convert: Callable[[Any], _T], **options: Any
    ) -> _T:
        """Send a request and convert the parsed answer, which is `None` if it is empty.

        It can be sent up to 3 times, so it must be harmless if it arrives twice.

        Args:
            method: The HTTP method.
            path: The path of the URL. Ids in it must be quoted.
            convert: What to make of the answer. Failing at that is an error of the provider.
            options: Passed to `httpx.AsyncClient.request`.

        Raises:
            RequestRefusedError: if the provider refuses the request.
            PaymentProviderError: if it can't be reached or the answer can't be understood.
        """
        for attempt in range(_ATTEMPTS):
            if attempt:
                await asyncio.sleep(_RETRY_DELAY * 2 ** (attempt - 1))
            response, reason = await self._send(method, path, options)
            if response is None:
                continue
            if response.is_success:
                return self._convert(response, convert)
            reason = self._describe(response)
            if response.status_code not in _TEMPORARY:
                raise RequestRefusedError(
                    f"{self._vendor} request failed: {reason}", response.status_code
                )
        raise PaymentProviderError(f"{self._vendor} request failed: {reason}")

    async def _send(
        self, method: str, path: str, options: dict[str, Any]
    ) -> tuple[httpx.Response | None, str]:
        """Return the answer, or `None` and the reason."""
        try:
            async with httpx.AsyncClient(
                base_url=self._base_url, timeout=_ATTEMPT_TIMEOUT, transport=self._transport
            ) as client:
                return await client.request(method, path, **options), ""
        except httpx.HTTPError as exc:
            return None, type(exc).__name__

    def _convert(self, response: httpx.Response, convert: Callable[[Any], _T]) -> _T:
        # Raising outside the `except` block keeps the original exception, which can have
        # customer data, out of `__context__` and so out of logged tracebacks.
        try:
            return convert(response.json() if response.content else None)
        except MALFORMED:
            pass
        raise PaymentProviderError(f"{self._vendor} request failed: malformed response")

    def _describe(self, response: httpx.Response) -> str:
        """The status and error code. The vendor's message is dropped: it can quote anything."""
        try:
            code = self._error_code(response.json())
        except MALFORMED:
            code = None
        known = isinstance(code, str) and _CODE.fullmatch(code)
        return f"status={response.status_code}" + (f" code={code}" if known else "")


def text(value: object) -> str:
    """Return `value` if it is a text that isn't empty."""
    if not isinstance(value, str) or not value:
        raise TypeError("Expected a text")
    return value


def plan_uuid(value: object) -> UUID | None:
    """Our plan id. `None` for anything else: other software can sell through the same account."""
    try:
        return UUID(text(value))
    except MALFORMED:
        return None
