"""`GenerationChainBuilder` — assembles the LCEL chain that answers a question (plan §4.4)."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any

from langchain_core.prompt_values import PromptValue
from langchain_core.prompts import PromptTemplate
from langchain_core.runnables import Runnable, RunnableLambda, RunnablePassthrough

from app.domain.generation.citations import Citation, cite_sources
from app.domain.generation.llm import ILLMProvider, LLMResponse
from app.domain.generation.markdown import MarkdownOutputParser
from app.domain.generation.prompts import ANSWER_PROMPT, TABLE_PROMPT, format_context
from app.domain.generation.tables import needs_narrative, render_results, render_unanswered
from app.domain.processing import ChunkFilter
from app.domain.retrieval import IRetriever, RetrievedChunk, TableResult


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

    `sources` are all chunks the answer may be based on. `citations` are those the
    answer refers to; empty if it cites none or the chain has no citation step.
    `tokens_used` is what the LLM call reported, see `LLMResponse`.
    """

    markdown: str
    sources: tuple[RetrievedChunk, ...]
    citations: tuple[Citation, ...] = ()
    tokens_used: int | None = None


#: Answers a request with pieces of the model's raw text, then the `GeneratedAnswer`.
AnswerStreamer = Callable[[GenerationRequest], AsyncGenerator[str | GeneratedAnswer, None]]


#: Stands in for the model's response where there is nothing to ask it.
_NO_RESPONSE = LLMResponse("")


class GenerationChainBuilder:
    """Builds the chain: retrieve → prompt → LLM → parse Markdown → cite sources.

    If the retriever returns a `TableResult`, the answer is made from it alone. Its
    table is rendered without the LLM, which only writes the sentences above it. A
    `TableResult` without a value never reaches the LLM: the reason is added to the
    answer, or is the answer if there are no other sources.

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

        It doesn't apply to answers from spreadsheets, which have a prompt of their own.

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
        llm_provider = self._llm_provider

        async def generate(state: dict[str, Any]) -> LLMResponse:
            if not _needs_llm(state):
                return _NO_RESPONSE
            return await llm_provider.generate(_prompt_value(state).to_string())

        # Annotated because mypy can't infer an async function's types here.
        generation: Runnable[dict[str, Any], LLMResponse] = RunnableLambda(generate)
        return self._prepare() | RunnablePassthrough.assign(response=generation) | self._finish()

    def build_streaming(self) -> AnswerStreamer:
        """Return the streaming variant of the chain, with the same steps and errors.

        The pieces it yields are the model's text as is. Parsing and citing need
        the whole text, so only the final `GeneratedAnswer` is validated. An answer
        from a spreadsheet has no pieces: its text is checked against the computed
        numbers first. Closing the generator stops the LLM call.
        """
        llm_provider = self._llm_provider
        prepare, finish = self._prepare(), self._finish()

        async def stream(
            request: GenerationRequest,
        ) -> AsyncGenerator[str | GeneratedAnswer, None]:
            state = await prepare.ainvoke(request)
            if not _needs_llm(state):
                yield await finish.ainvoke({**state, "response": _NO_RESPONSE})
                return
            async with aclosing(llm_provider.stream(_prompt_value(state).to_string())) as pieces:
                async for piece in pieces:
                    if isinstance(piece, LLMResponse):
                        yield await finish.ainvoke({**state, "response": piece})
                    elif not state["is_tabular"]:
                        yield piece

        return stream

    def _prepare(self) -> Runnable[GenerationRequest, dict[str, Any]]:
        """The steps before the LLM call: retrieve → prompt."""
        retriever, text_prompt = self._retriever, self._prompt

        async def retrieve(request: GenerationRequest) -> dict[str, Any]:
            sources = await retriever.retrieve(request.question, request.top_k, request.filters)
            tables = [source for source in sources if isinstance(source, TableResult)]
            answered = tuple(table for table in tables if table.answer.is_answered)
            passages = tuple(s for s in sources if not isinstance(s, TableResult))
            return {
                "question": request.question,
                "sources": answered or passages,
                "is_tabular": bool(answered),
                "unanswered": tuple(t for t in tables if not t.answer.is_answered),
            }

        def to_prompt(state: dict[str, Any]) -> PromptValue:
            template = TABLE_PROMPT if state["is_tabular"] else text_prompt
            return template.invoke(_prompt_variables(state))

        # Annotated for the same reason as in `build`.
        retrieval: Runnable[GenerationRequest, dict[str, Any]] = RunnableLambda(retrieve)
        return retrieval | RunnablePassthrough.assign(prompt=RunnableLambda(to_prompt))

    def _finish(self) -> Runnable[dict[str, Any], GeneratedAnswer]:
        """The steps after the LLM call: parse Markdown → cite sources."""
        return RunnablePassthrough.assign(markdown=RunnableLambda(_markdown)) | RunnableLambda(
            _cited_answer if self._cite_sources else _plain_answer
        )


def _prompt_value(state: dict[str, Any]) -> PromptValue:
    prompt: PromptValue = state["prompt"]
    return prompt


def _prompt_variables(state: dict[str, Any]) -> dict[str, str]:
    return {"question": state["question"], "context": format_context(state["sources"])}


def _needs_llm(state: dict[str, Any]) -> bool:
    if state["is_tabular"]:
        return any(map(needs_narrative, state["sources"]))
    # Without any source the model is told so, and says it in the user's language.
    return bool(state["sources"]) or not state["unanswered"]


def _markdown(state: dict[str, Any]) -> str:
    text = state["response"].text
    blocks = []
    if state["is_tabular"]:
        blocks.append(render_results(text, state["question"], state["sources"]))
    elif _needs_llm(state):
        blocks.append(MarkdownOutputParser().invoke(text))
    if state["unanswered"]:
        blocks.append(render_unanswered(state["unanswered"]))
    return "\n\n".join(blocks)


def _plain_answer(state: dict[str, Any]) -> GeneratedAnswer:
    return GeneratedAnswer(
        state["markdown"], state["sources"], tokens_used=state["response"].tokens_used
    )


def _cited_answer(state: dict[str, Any]) -> GeneratedAnswer:
    if not state["sources"] and state["unanswered"]:
        return _plain_answer(state)
    markdown, citations = cite_sources(state["markdown"], state["sources"])
    return GeneratedAnswer(markdown, state["sources"], citations, state["response"].tokens_used)
