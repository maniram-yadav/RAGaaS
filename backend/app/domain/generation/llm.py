"""`ILLMProvider` — the abstraction for generating text from a prompt.

Deliberately separate from `IEmbeddingProvider` (Interface Segregation, plan
§5). Concrete implementations live in `app.infrastructure.llm` and are resolved
via `app.core.llm_provider_factory.LLMProviderFactory`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import AsyncGenerator
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class LLMResponse:
    """The generated text and what it cost.

    `tokens_used` is the total (prompt and output) the provider reported for
    the call. It is `None` if the provider reported nothing, never an estimate.
    """

    text: str
    tokens_used: int | None = None


class ILLMProvider(ABC):
    """Strategy interface for LLM text generation.

    A provider is built with the configured model, temperature and token limit
    (`system_config.llm`), so callers normally pass only a prompt.
    """

    @abstractmethod
    async def generate(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> LLMResponse:
        """Return the model's response to `prompt`; its text is never blank.

        Args:
            prompt: The complete prompt.
            temperature: Overrides the configured temperature for this call.
            max_tokens: Overrides the configured output limit for this call.
                A response that reaches the limit is returned cut short.

        Raises:
            LLMProviderError: if the request fails or yields no text. Vendor
                SDK exceptions never escape.
        """

    async def stream(
        self,
        prompt: str,
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
    ) -> AsyncGenerator[str | LLMResponse, None]:
        """Yield the response's text in pieces, then the complete `LLMResponse`.

        The pieces are never empty and add up to the response's text. Parameters
        and errors are those of `generate`, but an error may follow pieces that
        were already yielded. Only a response that was yielded is complete.
        Closing the generator must stop the vendor request.

        This default yields the text of `generate` as a single piece. Providers
        that can stream override it.
        """
        response = await self.generate(prompt, temperature=temperature, max_tokens=max_tokens)
        yield response.text
        yield response
