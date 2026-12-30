"""`GenerationChainBuilder` composed over a fake retriever and LLM provider (STORY-021)."""

from __future__ import annotations

from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain_core.prompts import PromptTemplate
from markdown_it import MarkdownIt

from app.domain.generation import (
    Citation,
    GenerationChainBuilder,
    GenerationRequest,
    ILLMProvider,
    InvalidMarkdownError,
    LLMProviderError,
    LLMResponse,
)
from app.domain.processing import ChunkFilter, VectorStoreError
from app.domain.retrieval import IRetriever, RetrievedChunk
from tests.fakes import StreamingLLM

REPORT = RetrievedChunk(uuid4(), uuid4(), "Revenue grew {12%}.", "report.pdf", 3, 0.91)
NOTES = RetrievedChunk(uuid4(), uuid4(), "The north led.", "notes.txt", None, 0.42)
REQUEST = GenerationRequest("How did revenue {do}?", ChunkFilter(org_id="org-1"), top_k=5)


@pytest.fixture
def retriever() -> AsyncMock:
    mock = AsyncMock(spec=IRetriever)
    mock.retrieve.return_value = [REPORT, NOTES]
    return mock


@pytest.fixture
def llm() -> AsyncMock:
    mock = AsyncMock(spec=ILLMProvider)
    mock.generate.return_value = LLMResponse("##Growth\nRevenue grew 12% [1].", tokens_used=321)
    return mock


@pytest.fixture
def builder(retriever: AsyncMock, llm: AsyncMock) -> GenerationChainBuilder:
    return GenerationChainBuilder(retriever, llm)


async def test_answer_is_valid_markdown_citing_the_source_chunk(
    builder: GenerationChainBuilder,
) -> None:
    """The story's acceptance criterion."""
    answer = await builder.with_citations().build().ainvoke(REQUEST)

    assert answer.markdown == (
        "## Growth\nRevenue grew 12% [1].\n\n## Sources\n\n- [1] `report.pdf`, page 3"
    )
    assert answer.citations == (Citation(1, REPORT),)
    assert answer.sources == (REPORT, NOTES)
    tokens = MarkdownIt().parse(answer.markdown)
    assert [t.type for t in tokens if t.type.endswith("_open")] == [
        "heading_open",
        "paragraph_open",
        "heading_open",
        "bullet_list_open",
        "list_item_open",
        "paragraph_open",
    ]


async def test_retrieval_gets_the_question_and_tenant_filter(
    builder: GenerationChainBuilder, retriever: AsyncMock
) -> None:
    await builder.build().ainvoke(REQUEST)

    retriever.retrieve.assert_awaited_once_with(REQUEST.question, 5, REQUEST.filters)


async def test_prompt_holds_the_question_and_numbered_sources(
    builder: GenerationChainBuilder, llm: AsyncMock
) -> None:
    await builder.build().ainvoke(REQUEST)

    llm.generate.assert_awaited_once()
    prompt = llm.generate.await_args.args[0]
    assert "[1] report.pdf, page 3\nRevenue grew {12%}.\n\n[2] notes.txt\nThe north led." in prompt
    assert "Question: How did revenue {do}?" in prompt
    assert "Markdown" in prompt
    assert "cite the source's number" in prompt


async def test_citation_step_is_optional(builder: GenerationChainBuilder) -> None:
    answer = await builder.build().ainvoke(REQUEST)

    assert answer.markdown == "## Growth\nRevenue grew 12% [1]."
    assert answer.citations == ()
    assert answer.sources == (REPORT, NOTES)


async def test_token_usage_is_passed_through(
    builder: GenerationChainBuilder, llm: AsyncMock
) -> None:
    assert (await builder.build().ainvoke(REQUEST)).tokens_used == 321
    builder.with_citations()
    assert (await builder.build().ainvoke(REQUEST)).tokens_used == 321

    llm.generate.return_value = LLMResponse("Answer [1].")
    assert (await builder.build().ainvoke(REQUEST)).tokens_used is None


async def test_without_sources_a_made_up_citation_is_removed(
    builder: GenerationChainBuilder, retriever: AsyncMock, llm: AsyncMock
) -> None:
    retriever.retrieve.return_value = []

    answer = await builder.with_citations().build().ainvoke(REQUEST)

    assert "(no matching sources were found)" in llm.generate.await_args.args[0]
    assert "[1]" not in answer.markdown
    assert "No sources were cited" in answer.markdown
    assert (answer.sources, answer.citations) == ((), ())


async def test_custom_prompt_is_used(builder: GenerationChainBuilder, llm: AsyncMock) -> None:
    prompt = PromptTemplate.from_template("Q={question}")
    with pytest.raises(ValueError, match="context"):
        builder.with_prompt(prompt)

    prompt = PromptTemplate.from_template("Q={question} C={context}")
    await builder.with_prompt(prompt).build().ainvoke(REQUEST)

    assert llm.generate.await_args.args[0].startswith("Q=How did revenue {do}? C=[1] report.pdf")


async def test_errors_reach_the_caller_unchanged(
    builder: GenerationChainBuilder, retriever: AsyncMock, llm: AsyncMock
) -> None:
    chain = builder.build()

    llm.generate.return_value = LLMResponse("```markdown\n```", tokens_used=5)
    with pytest.raises(InvalidMarkdownError):
        await chain.ainvoke(REQUEST)

    llm.generate.side_effect = LLMProviderError("down")
    with pytest.raises(LLMProviderError):
        await chain.ainvoke(REQUEST)

    llm.generate.reset_mock()
    retriever.retrieve.side_effect = VectorStoreError("down")
    with pytest.raises(VectorStoreError):
        await chain.ainvoke(REQUEST)
    llm.generate.assert_not_awaited()


async def test_streaming_yields_raw_pieces_then_the_same_answer_as_the_plain_chain(
    builder: GenerationChainBuilder, retriever: AsyncMock, llm: AsyncMock
) -> None:
    streaming_llm = StreamingLLM("##Growth\n", "Revenue grew ", "12% [1].", tokens_used=321)
    streaming_builder = GenerationChainBuilder(retriever, streaming_llm).with_citations()

    *pieces, answer = [piece async for piece in streaming_builder.build_streaming()(REQUEST)]

    assert pieces == ["##Growth\n", "Revenue grew ", "12% [1]."]
    assert answer == await builder.with_citations().build().ainvoke(REQUEST)
    assert streaming_llm.prompts == [llm.generate.await_args.args[0]]
    retriever.retrieve.assert_awaited_with(REQUEST.question, 5, REQUEST.filters)


async def test_streaming_errors_reach_the_caller_unchanged(retriever: AsyncMock) -> None:
    async def collect(llm: ILLMProvider) -> list[object]:
        stream = GenerationChainBuilder(retriever, llm).build_streaming()
        return [piece async for piece in stream(REQUEST)]

    with pytest.raises(LLMProviderError, match="down"):
        await collect(StreamingLLM("Half an ans", LLMProviderError("down")))
    with pytest.raises(InvalidMarkdownError):
        await collect(StreamingLLM("```markdown\n", "```"))
    retriever.retrieve.side_effect = VectorStoreError("down")
    unused = StreamingLLM("x")
    with pytest.raises(VectorStoreError):
        await collect(unused)
    assert unused.prompts == []


async def test_closing_the_stream_stops_the_llm(retriever: AsyncMock) -> None:
    llm = StreamingLLM("one", "two")
    stream = GenerationChainBuilder(retriever, llm).build_streaming()(REQUEST)
    assert await anext(stream) == "one"

    await stream.aclose()

    assert llm.stopped.is_set()
    assert not llm.completed
