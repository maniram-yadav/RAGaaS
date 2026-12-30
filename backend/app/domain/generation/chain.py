"""`GenerationChainBuilder` — assembles the LCEL chain that answers a question (plan §4.4)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from langchain_core.prompt_values import PromptValue
from langchain_core.prompts import PromptTemplate
from langchain_core.runnables import Runnable, RunnableLambda, RunnablePassthrough

from app.domain.generation.citations import Citation, cite_sources
from app.domain.generation.llm import ILLMProvider, LLMResponse
from app.domain.generation.markdown import MarkdownOutputParser
from app.domain.generation.prompts import ANSWER_PROMPT, format_context
from app.domain.processing import ChunkFilter
from app.domain.retrieval import IRetriever, RetrievedChunk


@dataclass(frozen=True, slots=True)
class GenerationRequest:
    """A question and the chunks it may be answered from.

    `filters` carries the `org_id`, which must come from the authenticated
    user. `top_k` is the number of chunks to put in the prompt.
    """

    question: str
    filters: ChunkFilter
    top_k: int


@dataclass(frozen=True, slots=True)
class GeneratedAnswer:
    """A Markdown answer and where it came from.

    `sources` are all chunks the model was given. `citations` are those the
    answer refers to; empty if it cites none or the chain has no citation step.
    `tokens_used` is what the LLM call reported, see `LLMResponse`.
    """

    markdown: str
    sources: tuple[RetrievedChunk, ...]
    citations: tuple[Citation, ...] = ()
    tokens_used: int | None = None


class GenerationChainBuilder:
    """Builds the chain: retrieve → prompt → LLM → parse Markdown → cite sources.

    The LLM provider is passed in, resolved by the caller through
    `LLMProviderFactory`.
    """

    def __init__(self, retriever: IRetriever, llm_provider: ILLMProvider) -> None:
        self._retriever = retriever
        self._llm_provider = llm_provider
        self._prompt = ANSWER_PROMPT
        self._cite_sources = False

    def with_prompt(self, prompt: PromptTemplate) -> GenerationChainBuilder:
        """Use `prompt`, which must take exactly `context` and `question`.

        Raises:
            ValueError: if it takes other variables.
        """
        if set(prompt.input_variables) != {"context", "question"}:
            raise ValueError(
                f"The prompt must take 'context' and 'question', got {prompt.input_variables}"
            )
        self._prompt = prompt
        return self

    def with_citations(self) -> GenerationChainBuilder:
        """Add the step that checks the answer's citations and lists their sources."""
        self._cite_sources = True
        return self

    def build(self) -> Runnable[GenerationRequest, GeneratedAnswer]:
        """Return the chain. It is async only: call `ainvoke`, not `invoke`.

        Errors of the retriever and the LLM provider reach the caller
        unchanged; an answer without content raises `InvalidMarkdownError`.
        """
        retriever, llm_provider = self._retriever, self._llm_provider

        async def retrieve(request: GenerationRequest) -> dict[str, Any]:
            sources = await retriever.retrieve(request.question, request.top_k, request.filters)
            return {"question": request.question, "sources": tuple(sources)}

        async def generate(prompt: PromptValue) -> LLMResponse:
            return await llm_provider.generate(prompt.to_string())

        # Annotated because mypy can't infer an async function's types here.
        retrieval: Runnable[GenerationRequest, dict[str, Any]] = RunnableLambda(retrieve)
        generation: Runnable[PromptValue, LLMResponse] = RunnableLambda(generate)
        return (
            retrieval
            | RunnablePassthrough.assign(
                response=RunnableLambda(_prompt_variables) | self._prompt | generation
            )
            | RunnablePassthrough.assign(
                markdown=RunnableLambda(_response_text) | MarkdownOutputParser()
            )
            | RunnableLambda(_cited_answer if self._cite_sources else _plain_answer)
        )


def _prompt_variables(state: dict[str, Any]) -> dict[str, str]:
    return {"question": state["question"], "context": format_context(state["sources"])}


def _response_text(state: dict[str, Any]) -> str:
    response: LLMResponse = state["response"]
    return response.text


def _plain_answer(state: dict[str, Any]) -> GeneratedAnswer:
    return GeneratedAnswer(
        state["markdown"], state["sources"], tokens_used=state["response"].tokens_used
    )


def _cited_answer(state: dict[str, Any]) -> GeneratedAnswer:
    markdown, citations = cite_sources(state["markdown"], state["sources"])
    return GeneratedAnswer(markdown, state["sources"], citations, state["response"].tokens_used)
