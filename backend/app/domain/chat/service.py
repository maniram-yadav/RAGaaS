"""Chat services: answering a question within a conversation, and managing conversations."""

from __future__ import annotations

import logging
import time
from collections.abc import AsyncGenerator
from contextlib import aclosing
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from app.domain.chat.entities import Conversation, ConversationHistory, Message, MessageRole
from app.domain.chat.errors import (
    AnswerGenerationError,
    ConversationNotFoundError,
    MessageRejectedError,
)
from app.domain.chat.repository import IConversationRepository
from app.domain.generation import (
    GeneratedAnswer,
    GenerationRequest,
    InvalidMarkdownError,
    LLMProviderError,
)
from app.domain.processing import ChunkFilter, EmbeddingProviderError, VectorStoreError
from app.domain.retrieval import RetrievedChunk, TableResult
from app.domain.safety import IntentHandler, MessageContext, MessageRouter, SafetyPipelineRunner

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
    """Checks each message, has the handler for its intent answer it, and records both turns.

    `pipeline` must mask PII and end with intent classification. Only the text it
    returns is stored or used; the text the user sent goes nowhere else. `top_k` is
    the number of chunks each answer may be based on.
    """

    def __init__(
        self,
        repository: IConversationRepository,
        pipeline: SafetyPipelineRunner,
        router: MessageRouter,
        top_k: int,
    ) -> None:
        self._repository = repository
        self._conversations = ConversationService(repository)
        self._pipeline = pipeline
        self._router = router
        self._top_k = top_k

    async def send_message(
        self, org_id: str, user_id: UUID, text: str, conversation_id: UUID | None = None
    ) -> Message:
        """Check and answer the message `text`, and return the stored answer.

        Starts a new conversation if `conversation_id` is `None`. The checked
        question is stored before it is answered, so it is kept if answering
        fails; no answer is stored in that case.

        Raises:
            ConversationNotFoundError: if the user has no such conversation, or
                it is deleted while the answer is being generated.
            MessageRejectedError: if the pipeline refuses the message.
            AnswerGenerationError: if retrieval or generation fails.

        Errors of a check that fails are passed on. Nothing is stored then, nor for
        a refused message.
        """
        question, handler = await self._check(org_id, user_id, text, conversation_id)
        conversation_id = await self._store_question(question, conversation_id)

        started = time.perf_counter()
        try:
            answer = await handler.answer(self._request(question))
        except _ANSWER_ERRORS as exc:
            raise _answer_failed(conversation_id, exc) from exc
        return await self._store_answer(org_id, conversation_id, answer, started)

    async def stream_message(
        self, org_id: str, user_id: UUID, text: str, conversation_id: UUID | None = None
    ) -> AnswerStream:
        """Like `send_message`, but return the answer while it is being generated.

        The message is checked and the question stored before this returns, so
        only `AnswerGenerationError` and a conversation deleted meanwhile are left
        for the stream to raise.
        """
        question, handler = await self._check(org_id, user_id, text, conversation_id)
        conversation_id = await self._store_question(question, conversation_id)
        return AnswerStream(
            conversation_id, self._stream_answer(handler, conversation_id, question)
        )

    async def _stream_answer(
        self, handler: IntentHandler, conversation_id: UUID, question: MessageContext
    ) -> AsyncGenerator[str | Message, None]:
        started = time.perf_counter()
        answer: GeneratedAnswer | None = None
        try:
            async with aclosing(handler.stream(self._request(question))) as pieces:
                async for piece in pieces:
                    if isinstance(piece, GeneratedAnswer):
                        answer = piece
                    else:
                        yield piece
        except _ANSWER_ERRORS as exc:
            raise _answer_failed(conversation_id, exc) from exc
        if answer is None:
            raise RuntimeError("The answer stream ended without an answer")
        yield await self._store_answer(question.org_id, conversation_id, answer, started)

    async def _check(
        self, org_id: str, user_id: UUID, text: str, conversation_id: UUID | None
    ) -> tuple[MessageContext, IntentHandler]:
        """Return the message as the pipeline leaves it, and what answers it.

        Nothing is stored yet, so a refused message, a failed check or an intent
        without a handler leaves nothing behind. The conversation comes first,
        because a check can cost money and uses up the rate limit.
        """
        if conversation_id is not None:
            await self._conversations.get_conversation(org_id, user_id, conversation_id)
        question = await self._pipeline.run(MessageContext(org_id, user_id, text))
        if question.rejection is not None:
            raise MessageRejectedError(question.rejection)
        return question, self._router.route(question.intent)

    def _request(self, question: MessageContext) -> GenerationRequest:
        return GenerationRequest(question.text, ChunkFilter(org_id=question.org_id), self._top_k)

    async def _store_question(self, question: MessageContext, conversation_id: UUID | None) -> UUID:
        """Store the question, in a new conversation if none is given; returns its id."""
        if conversation_id is None:
            conversation = await self._repository.create_conversation(
                Conversation(question.org_id, question.user_id, _title_from(question.text))
            )
            conversation_id = conversation.id
        await self._repository.add_message(
            question.org_id,
            Message(
                conversation_id,
                MessageRole.USER,
                question.text,
                intent=question.intent,
                masked_entities_json=question.masked_entities,
            ),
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
