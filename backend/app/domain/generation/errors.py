"""Domain-level errors for the generation module."""

from __future__ import annotations


class LLMProviderError(Exception):
    """Raised when an `ILLMProvider` is misconfigured or fails to produce text.

    The message is safe to log or store: implementations must never include
    credentials, prompt content or raw vendor error text.
    """


class InvalidMarkdownError(Exception):
    """Raised when an LLM's output can't be turned into a Markdown answer."""
