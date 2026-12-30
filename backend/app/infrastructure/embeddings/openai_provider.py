"""`OpenAIEmbeddingProvider` — `IEmbeddingProvider` backed by OpenAI's API.

Self-registers under `"openai"` in `app.core.embedding_provider_factory`.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Any, TypeVar

import httpx
import openai
from langchain_openai import OpenAIEmbeddings
from pydantic import SecretStr

from app.core.embedding_provider_factory import register_embedding_provider
from app.core.settings import get_settings
from app.domain.processing.embedding import IEmbeddingProvider, Vector
from app.domain.processing.errors import EmbeddingProviderError

#: Texts per API request. OpenAI caps the total tokens of one request (300k),
#: which LangChain's default of 1000 texts can exceed at our chunk sizes.
_BATCH_SIZE = 256

_T = TypeVar("_T")


class OpenAIEmbeddingProvider(IEmbeddingProvider):
    """Embeds text with an OpenAI embedding model through `langchain-openai`."""

    def __init__(
        self,
        api_key: SecretStr,
        model: str,
        http_async_client: httpx.AsyncClient | None = None,
    ) -> None:
        """Create the provider.

        Args:
            api_key: OpenAI API key.
            model: Embedding model name, e.g. `text-embedding-3-small`.
            http_async_client: Custom HTTP client (used by tests to stay offline).

        Raises:
            EmbeddingProviderError: if `api_key` is empty.
        """
        if not api_key.get_secret_value():
            raise EmbeddingProviderError("OPENAI_API_KEY is not set")
        self._model = model
        self._client = OpenAIEmbeddings(
            api_key=api_key,
            model=model,
            chunk_size=_BATCH_SIZE,
            http_async_client=http_async_client,
            # Send plain text. The default tokenizes locally first, which makes
            # tiktoken do a blocking download from another host, and silently
            # averages over-long texts; we prefer OpenAI's explicit error.
            check_embedding_ctx_length=False,
        )

    @property
    def model(self) -> str:
        """The configured embedding model name."""
        return self._model

    async def embed_documents(self, texts: list[str]) -> list[Vector]:
        return await _translate_errors(self._client.aembed_documents(texts))

    async def embed_query(self, text: str) -> Vector:
        return await _translate_errors(self._client.aembed_query(text))


async def _translate_errors(call: Awaitable[_T]) -> _T:
    """Await `call`, converting SDK errors to `EmbeddingProviderError`.

    OpenAI's own message is dropped because it can quote part of the API key
    (401s). Raising outside the `except` block keeps the original exception
    out of `__context__`, so it can't reach a logged traceback either.
    """
    try:
        return await call
    except openai.OpenAIError as exc:
        reason = _describe(exc)
    raise EmbeddingProviderError(f"OpenAI embedding request failed: {reason}")


def _describe(exc: openai.OpenAIError) -> str:
    details = [type(exc).__name__]
    if isinstance(exc, openai.APIStatusError):
        details.append(f"status={exc.status_code}")
    if isinstance(exc, openai.APIError) and exc.code:
        details.append(f"code={exc.code}")
    return " ".join(details)


@register_embedding_provider("openai")
def _build_openai_embedding_provider(llm_section: dict[str, Any]) -> IEmbeddingProvider:
    """Registry builder: model from `system_config.llm`, API key from the env layer."""
    return OpenAIEmbeddingProvider(
        api_key=get_settings().openai_api_key,
        model=llm_section["embedding_model"],
    )
