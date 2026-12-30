"""`OpenAIModerationProvider` — `IModerationProvider` backed by OpenAI's moderation API.

Self-registers under `"openai"` in `app.core.moderation_provider_factory`.
"""

from __future__ import annotations

import asyncio
from typing import Any

import httpx
import openai
from openai.types import ModerationCreateResponse
from pydantic import SecretStr

from app.core.moderation_provider_factory import register_moderation_provider
from app.core.settings import get_settings
from app.domain.safety.moderation import (
    IModerationProvider,
    ModerationProviderError,
    ModerationResult,
)

_MODEL = "omni-moderation-latest"

#: Seconds for one attempt, and for the whole check with the SDK's retries. The
#: SDK's own default is 10 minutes per attempt, and the user is waiting.
_ATTEMPT_TIMEOUT = 5.0
_TOTAL_TIMEOUT = 10.0


class OpenAIModerationProvider(IModerationProvider):
    """Blocks whatever OpenAI's moderation model flags, in any category."""

    def __init__(
        self,
        api_key: SecretStr,
        http_async_client: httpx.AsyncClient | None = None,
        total_timeout: float = _TOTAL_TIMEOUT,
    ) -> None:
        """Create the provider.

        Args:
            api_key: OpenAI API key.
            http_async_client: Custom HTTP client (used by tests to stay offline).
            total_timeout: Seconds after which a check fails, retries included.

        Raises:
            ModerationProviderError: if `api_key` is empty.
        """
        if not api_key.get_secret_value():
            raise ModerationProviderError("OPENAI_MODERATION_API_KEY is not set")
        self._total_timeout = total_timeout
        self._client = openai.AsyncOpenAI(
            api_key=api_key.get_secret_value(),
            timeout=_ATTEMPT_TIMEOUT,
            http_client=http_async_client,
        )

    async def check(self, text: str) -> ModerationResult:
        """Check `text`, converting errors to `ModerationProviderError`.

        OpenAI's own message is dropped because it can quote part of the API key
        (401s). Raising outside the `except` block keeps the original exception
        out of `__context__`, so it can't reach a logged traceback either.
        """
        try:
            async with asyncio.timeout(self._total_timeout):
                response = await self._client.moderations.create(input=text, model=_MODEL)
            return _to_result(response)
        except (openai.OpenAIError, TimeoutError) as exc:
            reason = _describe(exc)
        except (AttributeError, TypeError, ValueError):
            # The SDK doesn't validate responses, so a malformed one shows up here.
            reason = "malformed response"
        raise ModerationProviderError(f"OpenAI moderation request failed: {reason}")


def _to_result(response: ModerationCreateResponse) -> ModerationResult:
    [result] = response.results
    if not isinstance(result.flagged, bool):
        raise TypeError("`flagged` is not a boolean")
    # By alias, to get OpenAI's names ("hate/threatening"). Includes categories
    # that this version of the SDK doesn't know.
    categories = result.categories.model_dump(by_alias=True)
    found = tuple(name for name, is_found in categories.items() if is_found)
    if result.flagged and not found:
        found = ("unspecified",)
    return ModerationResult(found)


def _describe(exc: openai.OpenAIError | TimeoutError) -> str:
    details = [type(exc).__name__]
    if isinstance(exc, openai.APIStatusError):
        details.append(f"status={exc.status_code}")
    if isinstance(exc, openai.APIError) and exc.code:
        details.append(f"code={exc.code}")
    return " ".join(details)


@register_moderation_provider("openai")
def _build_openai_moderation_provider(_moderation_section: dict[str, Any]) -> IModerationProvider:
    """Registry builder: API key from the env layer."""
    return OpenAIModerationProvider(api_key=get_settings().openai_moderation_api_key)
