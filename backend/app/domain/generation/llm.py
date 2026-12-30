"""`ILLMProvider` — the abstraction for generating text from a prompt.

Deliberately separate from `IEmbeddingProvider` (Interface Segregation, plan
§5). Concrete implementations live in `app.infrastructure.llm` and are resolved
via `app.core.llm_provider_factory.LLMProviderFactory`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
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
