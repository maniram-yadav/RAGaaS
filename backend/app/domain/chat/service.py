"""Chat services: answering a question within a conversation, and managing conversations."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langchain_core.runnables import Runnable

from app.domain.chat.entities import Conversation, ConversationHistory, Message, MessageRole
from app.domain.chat.errors import AnswerGenerationError, ConversationNotFoundError
from app.domain.chat.repository import IConversationRepository
from app.domain.generation import (
    AnswerStreamer,
    GeneratedAnswer,
    GenerationRequest,
    InvalidMarkdownError,
    LLMProviderError,
)
from app.domain.processing import ChunkFilter, EmbeddingProviderError, VectorStoreError
from app.domain.retrieval import RetrievedChunk, TableResult

logger = logging.getLogger(__name__)

#: Kept short for display; the store allows 255 characters.
_MAX_TITLE_LENGTH = 80

#: What can fail while answering. Their messages never hold credentials or content.
_ANSWER_ERRORS = (
    EmbeddingProviderError,
    InvalidMarkdownError,
    LLMProviderError,
    VectorStoreError,
)


class ConversationService:
    """Access to a user's own conversations.

    `IConversationRepository` only isolates orgs. This adds the check that the
    conversation belongs to the user: anyone else's is reported as not found.
    """

    def __init__(self, repository: IConversationRepository) -> None:
        self._repository = repository

    async def list_conversations(self, org_id: str, user_id: UUID) -> list[Conversation]:
        """Return the user's conversations, last active first."""
        return await self._repository.list_conversations(org_id, user_id)

    async def get_conversation(
        self, org_id: str, user_id: UUID, conversation_id: UUID
    ) -> ConversationHistory:
        """Return the user's conversation with its messages, oldest first.

        Raises:
            ConversationNotFoundError: if the user has no such conversation.
        """
        history = await self._repository.get_conversation(org_id, conversation_id)
        if history is None or history.conversation.user_id != user_id:
            raise ConversationNotFoundError(conversation_id)
        return history

    async def delete_conversation(self, org_id: str, user_id: UUID, conversation_id: UUID) -> None:
        """Delete the user's conversation and its messages.

        Raises:
            ConversationNotFoundError: if the user has no such conversation.
        """
        await self.get_conversation(org_id, user_id, conversation_id)
        await self._repository.delete_conversation(org_id, conversation_id)


@dataclass(frozen=True, slots=True)
class AnswerStream:
    """An answer being generated in `conversation_id`, which already holds the question.

    `pieces` yields parts of the model's raw Markdown, then the stored `Message`,
    whose text is validated and replaces them. Nothing is generated until it is
    iterated, and closing it early stops the generation without storing an answer.
    It raises the errors of `ChatService.send_message`.
    """

    conversation_id: UUID
    pieces: AsyncGenerator[str | Message, None]


class ChatService:
    """Answers questions with the generation chain and records both turns.

    `chain` must include the citation step, and `top_k` is the number of chunks
    each answer may be based on. `answer_streamer` is the chain's streaming
    variant, needed only for `stream_message`.
    """

    def __init__(
        self,
        repository: IConversationRepository,
        chain: Runnable[GenerationRequest, GeneratedAnswer],
        top_k: int,
        answer_streamer: AnswerStreamer | None = None,
    ) -> None:
        self._repository = repository
        self._conversations = ConversationService(repository)
        self._chain = chain
        self._top_k = top_k
        self._answer_streamer = answer_streamer

    async def send_message(
        self, org_id: str, user_id: UUID, question: str, conversation_id: UUID | None = None
    ) -> Message:
        """Answer `question` from the org's documents and return the stored answer.

        Starts a new conversation if `conversation_id` is `None`. The question
        is stored first, so it is kept if answering fails; no answer is stored
        in that case. `question` must not be blank.

        Raises:
            ConversationNotFoundError: if the user has no such conversation, or
                it is deleted while the answer is being generated.
            AnswerGenerationError: if retrieval or generation fails.
        """
        conversation_id = await self._store_question(org_id, user_id, question, conversation_id)

        started = time.perf_counter()
        try:
            answer = await self._chain.ainvoke(self._request(org_id, question))
        except _ANSWER_ERRORS as exc:
            raise _answer_failed(conversation_id, exc) from exc
        return await self._store_answer(org_id, conversation_id, answer, started)

    async def stream_message(
        self, org_id: str, user_id: UUID, question: str, conversation_id: UUID | None = None
    ) -> AnswerStream:
        """Like `send_message`, but return the answer while it is being generated.

        The question is stored before this returns.

        Raises:
            ConversationNotFoundError: if the user has no such conversation.
        """
        if self._answer_streamer is None:
            raise RuntimeError("This ChatService was built without an answer streamer")
        conversation_id = await self._store_question(org_id, user_id, question, conversation_id)
        pieces = self._stream_answer(self._answer_streamer, org_id, conversation_id, question)
        return AnswerStream(conversation_id, pieces)

    async def _stream_answer(
        self, answer_streamer: AnswerStreamer, org_id: str, conversation_id: UUID, question: str
    ) -> AsyncGenerator[str | Message, None]:
        started = time.perf_counter()
        answer: GeneratedAnswer | None = None
        try:
            async with aclosing(answer_streamer(self._request(org_id, question))) as pieces:
                async for piece in pieces:
                    if isinstance(piece, GeneratedAnswer):
                        answer = piece
                    else:
                        yield piece
        except _ANSWER_ERRORS as exc:
            raise _answer_failed(conversation_id, exc) from exc
        if answer is None:
            raise RuntimeError("The answer streamer ended without an answer")
        yield await self._store_answer(org_id, conversation_id, answer, started)

    def _request(self, org_id: str, question: str) -> GenerationRequest:
        return GenerationRequest(question, ChunkFilter(org_id=org_id), self._top_k)

    async def _store_question(
        self, org_id: str, user_id: UUID, question: str, conversation_id: UUID | None
    ) -> UUID:
        """Store the question, in a new conversation if none is given; returns its id."""
        if conversation_id is None:
            conversation = await self._repository.create_conversation(
                Conversation(org_id=org_id, user_id=user_id, title=_title_from(question))
            )
            conversation_id = conversation.id
        else:
            await self._conversations.get_conversation(org_id, user_id, conversation_id)
        await self._repository.add_message(
            org_id, Message(conversation_id, MessageRole.USER, question)
        )
        return conversation_id

    async def _store_answer(
        self, org_id: str, conversation_id: UUID, answer: GeneratedAnswer, started: float
    ) -> Message:
        latency_ms = round((time.perf_counter() - started) * 1000)
        return await self._repository.add_message(
            org_id,
            Message(
                conversation_id,
                MessageRole.ASSISTANT,
                answer.markdown,
                sources_json=_sources_json(answer),
                tokens_used=answer.tokens_used,
                latency_ms=latency_ms,
            ),
        )


def _answer_failed(conversation_id: UUID, exc: Exception) -> AnswerGenerationError:
    logger.warning(
        "No answer for conversation %s: %s: %s", conversation_id, type(exc).__name__, exc
    )
    return AnswerGenerationError(conversation_id)


def _title_from(question: str) -> str:
    title = " ".join(question.split())
    if len(title) <= _MAX_TITLE_LENGTH:
        return title
    return title[: _MAX_TITLE_LENGTH - 1].rstrip() + "…"


def _sources_json(answer: GeneratedAnswer) -> list[dict[str, Any]]:
    """Describe every chunk the model was given, in prompt order.

    `number` is the `n` of the answer's `[n]` markers. The chunk's text is left
    out: it would keep document content alive in the chat history. Answers stored
    before STORY-033A have no `table`.
    """
    cited = {citation.number for citation in answer.citations}
    return [
        {
            "number": number,
            "cited": number in cited,
            "document_id": str(chunk.document_id),
            "chunk_id": str(chunk.chunk_id),
            "source": chunk.source,
            "page": chunk.page,
            "score": chunk.score,
            "table": _table_json(chunk),
        }
        for number, chunk in enumerate(answer.sources, start=1)
    ]


def _table_json(chunk: RetrievedChunk) -> dict[str, Any] | None:
    """Name the sheet and columns a result comes from; `None` if it isn't from a spreadsheet."""
    if not isinstance(chunk, TableResult):
        return None
    return {"sheet": chunk.answer.table_name, "columns": list(chunk.answer.source_columns)}
