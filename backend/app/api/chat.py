"""`/api/chat/*` and `/api/conversations/*` routers (STORY-023).

Thin adapters over `ChatService`/`ConversationService`; the interfaces those
need are resolved here through their factories. Messages go straight to
retrieval and generation: there is no safety pipeline or intent routing yet
(STORY-044).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from fastapi.responses import JSONResponse
from langchain_core.runnables import Runnable
from pydantic import BaseModel, StringConstraints

from app.api.deps import get_current_user, org_id_for
from app.core.config import ConfigService, get_config_service
from app.core.embedding_provider_factory import (
    EmbeddingProviderFactory,
    get_embedding_provider_factory,
)
from app.core.llm_provider_factory import LLMProviderFactory, get_llm_provider_factory
from app.core.repository_factory import RepositoryFactory, get_repository_factory
from app.core.vector_store_factory import VectorStoreFactory, get_vector_store_factory
from app.domain.chat import (
    AnswerGenerationError,
    ChatService,
    Conversation,
    ConversationNotFoundError,
    ConversationService,
    IConversationRepository,
    Message,
)
from app.domain.generation import (
    GeneratedAnswer,
    GenerationChainBuilder,
    GenerationRequest,
    LLMProviderError,
)
from app.domain.processing import EmbeddingProviderError
from app.domain.retrieval import SemanticRetriever
from app.domain.users.entities import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["chat"])


class ChatMessageRequest(BaseModel):
    """Request body for sending a message."""

    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class SourceResponse(BaseModel):
    """A chunk the model was given; `number` is the `n` of the answer's `[n]` markers."""

    number: int
    cited: bool
    document_id: UUID
    chunk_id: UUID
    source: str
    page: int | None
    score: float


class MessageResponse(BaseModel):
    """Public projection of a `Message`. `sources` is `null` for user messages."""

    id: UUID
    role: str
    content_markdown: str
    sources: list[SourceResponse] | None
    tokens_used: int | None
    latency_ms: int | None
    created_at: datetime

    @classmethod
    def from_domain(cls, message: Message) -> MessageResponse:
        sources = message.sources_json
        return cls(
            id=message.id,
            role=message.role.value,
            content_markdown=message.content_markdown,
            sources=None if sources is None else [SourceResponse(**source) for source in sources],
            tokens_used=message.tokens_used,
            latency_ms=message.latency_ms,
            created_at=message.created_at,
        )


class ChatMessageResponse(BaseModel):
    """The assistant's answer and the conversation it belongs to."""

    conversation_id: UUID
    message: MessageResponse


class ConversationResponse(BaseModel):
    """Public projection of a `Conversation`."""

    id: UUID
    title: str
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_domain(cls, conversation: Conversation) -> ConversationResponse:
        return cls(
            id=conversation.id,
            title=conversation.title,
            created_at=conversation.created_at,
            updated_at=conversation.updated_at,
        )


class ConversationDetailResponse(ConversationResponse):
    """A conversation with its messages, oldest first."""

    messages: list[MessageResponse]


class AnswerFailedResponse(BaseModel):
    """Body of a 502. Send the retry to `conversation_id`, which holds the question."""

    detail: str
    conversation_id: UUID


async def get_conversation_repository(
    repository_factory: RepositoryFactory = Depends(get_repository_factory),
) -> IConversationRepository:
    """Resolve the active `IConversationRepository`."""
    return await repository_factory.get_conversation_repository()


def get_conversation_service(
    repository: IConversationRepository = Depends(get_conversation_repository),
) -> ConversationService:
    """Build the `ConversationService`."""
    return ConversationService(repository)


async def get_generation_chain(
    embedding_provider_factory: EmbeddingProviderFactory = Depends(get_embedding_provider_factory),
    vector_store_factory: VectorStoreFactory = Depends(get_vector_store_factory),
    llm_provider_factory: LLMProviderFactory = Depends(get_llm_provider_factory),
) -> Runnable[GenerationRequest, GeneratedAnswer]:
    """Build the chain from the active providers.

    Raises:
        fastapi.HTTPException: 503 if a provider has no credentials. This
            happens before anything of the request is stored.
    """
    try:
        retriever = SemanticRetriever(
            await embedding_provider_factory.get(), await vector_store_factory.get()
        )
        llm_provider = await llm_provider_factory.get()
    except (EmbeddingProviderError, LLMProviderError) as exc:
        logger.error("Chat is not configured: %s", exc)
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Chat is not available"
        ) from exc
    return GenerationChainBuilder(retriever, llm_provider).with_citations().build()


async def get_chat_service(
    repository: IConversationRepository = Depends(get_conversation_repository),
    chain: Runnable[GenerationRequest, GeneratedAnswer] = Depends(get_generation_chain),
    config_service: ConfigService = Depends(get_config_service),
) -> ChatService:
    """Build the `ChatService` with the configured `retrieval.top_k`."""
    section = {
        **config_service.default_section("retrieval"),
        **await config_service.get("retrieval"),
    }
    return ChatService(repository, chain, int(section["top_k"]))


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")


async def _answer(
    chat_service: ChatService, user: User, question: str, conversation_id: UUID | None
) -> ChatMessageResponse | JSONResponse:
    try:
        answer = await chat_service.send_message(
            org_id_for(user), user.id, question, conversation_id
        )
    except ConversationNotFoundError as exc:
        raise _not_found() from exc
    except AnswerGenerationError as exc:
        body = AnswerFailedResponse(
            detail="The answer could not be generated. Please try again.",
            conversation_id=exc.conversation_id,
        )
        return JSONResponse(body.model_dump(mode="json"), status.HTTP_502_BAD_GATEWAY)
    return ChatMessageResponse(
        conversation_id=answer.conversation_id, message=MessageResponse.from_domain(answer)
    )


# The plan's optional path segment, `/chat/{conversation_id?}/message`, takes two routes.
@router.post(
    "/chat/message",
    response_model=ChatMessageResponse,
    status_code=status.HTTP_201_CREATED,
    responses={status.HTTP_502_BAD_GATEWAY: {"model": AnswerFailedResponse}},
)
async def start_conversation(
    body: ChatMessageRequest,
    current_user: User = Depends(get_current_user),
    chat_service: ChatService = Depends(get_chat_service),
) -> ChatMessageResponse | JSONResponse:
    """Answer the first message of a new conversation."""
    return await _answer(chat_service, current_user, body.message, None)


@router.post(
    "/chat/{conversation_id}/message",
    response_model=ChatMessageResponse,
    status_code=status.HTTP_201_CREATED,
    responses={status.HTTP_502_BAD_GATEWAY: {"model": AnswerFailedResponse}},
)
async def send_message(
    conversation_id: UUID,
    body: ChatMessageRequest,
    current_user: User = Depends(get_current_user),
    chat_service: ChatService = Depends(get_chat_service),
) -> ChatMessageResponse | JSONResponse:
    """Answer a message in one of the caller's conversations."""
    return await _answer(chat_service, current_user, body.message, conversation_id)


@router.get("/conversations", response_model=list[ConversationResponse])
async def list_conversations(
    current_user: User = Depends(get_current_user),
    conversations: ConversationService = Depends(get_conversation_service),
) -> list[ConversationResponse]:
    """List the caller's conversations, last active first."""
    found = await conversations.list_conversations(org_id_for(current_user), current_user.id)
    return [ConversationResponse.from_domain(conversation) for conversation in found]


@router.get("/conversations/{conversation_id}", response_model=ConversationDetailResponse)
async def get_conversation(
    conversation_id: UUID,
    current_user: User = Depends(get_current_user),
    conversations: ConversationService = Depends(get_conversation_service),
) -> ConversationDetailResponse:
    """Fetch one of the caller's conversations with its messages."""
    try:
        history = await conversations.get_conversation(
            org_id_for(current_user), current_user.id, conversation_id
        )
    except ConversationNotFoundError as exc:
        raise _not_found() from exc
    return ConversationDetailResponse(
        **ConversationResponse.from_domain(history.conversation).model_dump(),
        messages=[MessageResponse.from_domain(message) for message in history.messages],
    )


@router.delete(
    "/conversations/{conversation_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_model=None,
)
async def delete_conversation(
    conversation_id: UUID,
    current_user: User = Depends(get_current_user),
    conversations: ConversationService = Depends(get_conversation_service),
) -> None:
    """Delete one of the caller's conversations and its messages."""
    try:
        await conversations.delete_conversation(
            org_id_for(current_user), current_user.id, conversation_id
        )
    except ConversationNotFoundError as exc:
        raise _not_found() from exc
