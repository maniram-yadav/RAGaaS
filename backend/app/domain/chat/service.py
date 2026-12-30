"""Chat services: answering a question within a conversation, and managing conversations."""

from __future__ import annotations

import logging
import time
from typing import Any
from uuid import UUID

from langchain_core.runnables import Runnable

from app.domain.chat.entities import Conversation, ConversationHistory, Message, MessageRole
from app.domain.chat.errors import AnswerGenerationError, ConversationNotFoundError
from app.domain.chat.repository import IConversationRepository
from app.domain.generation import (
    GeneratedAnswer,
    GenerationRequest,
    InvalidMarkdownError,
    LLMProviderError,
)
from app.domain.processing import ChunkFilter, EmbeddingProviderError, VectorStoreError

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


class ChatService:
    """Answers questions with the generation chain and records both turns.

    `chain` must include the citation step, and `top_k` is the number of chunks
    each answer may be based on.
    """

    def __init__(
        self,
        repository: IConversationRepository,
        chain: Runnable[GenerationRequest, GeneratedAnswer],
        top_k: int,
    ) -> None:
        self._repository = repository
        self._conversations = ConversationService(repository)
        self._chain = chain
        self._top_k = top_k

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

        started = time.perf_counter()
        try:
            answer = await self._chain.ainvoke(
                GenerationRequest(question, ChunkFilter(org_id=org_id), self._top_k)
            )
        except _ANSWER_ERRORS as exc:
            logger.warning(
                "No answer for conversation %s: %s: %s", conversation_id, type(exc).__name__, exc
            )
            raise AnswerGenerationError(conversation_id) from exc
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


def _title_from(question: str) -> str:
    title = " ".join(question.split())
    if len(title) <= _MAX_TITLE_LENGTH:
        return title
    return title[: _MAX_TITLE_LENGTH - 1].rstrip() + "…"


def _sources_json(answer: GeneratedAnswer) -> list[dict[str, Any]]:
    """Describe every chunk the model was given, in prompt order.

    `number` is the `n` of the answer's `[n]` markers. The chunk's text is left
    out: it would keep document content alive in the chat history.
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
        }
        for number, chunk in enumerate(answer.sources, start=1)
    ]
