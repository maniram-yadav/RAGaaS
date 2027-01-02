"""`/api/chat/*` and `/api/conversations/*` routers (STORY-023, streaming: STORY-024A).

Thin adapters over `ChatService`/`ConversationService`; the interfaces those
need are resolved here through their factories. Every message goes through the
safety pipeline first, and its intent decides what answers it (STORY-044).
"""

from __future__ import annotations

import json
import logging
from collections.abc import AsyncGenerator
from contextlib import aclosing
from datetime import datetime
from functools import partial
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Response, status
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, StringConstraints
from starlette.types import Send

from app.api.deps import get_current_user, get_rate_limiter, org_id_for
from app.api.quotas import get_quota_service, quota_check_failed
from app.core.config import ConfigService, get_config_service
from app.core.embedding_provider_factory import (
    EmbeddingProviderFactory,
    get_embedding_provider_factory,
)
from app.core.llm_provider_factory import LLMProviderFactory, get_llm_provider_factory
from app.core.moderation_provider_factory import (
    ModerationProviderFactory,
    get_moderation_provider_factory,
)
from app.core.repository_factory import RepositoryFactory, get_repository_factory
from app.core.vector_store_factory import VectorStoreFactory, get_vector_store_factory
from app.domain.billing import (
    QUOTA_EXCEEDED,
    MeteredLLMProvider,
    QuotaCheckError,
    QuotaService,
    TokenQuotaHandler,
)
from app.domain.chat import (
    AnswerGenerationError,
    AnswerStream,
    ChatService,
    Conversation,
    ConversationNotFoundError,
    ConversationService,
    IConversationRepository,
    Message,
    MessageRejectedError,
)
from app.domain.generation import GenerationChainBuilder, ILLMProvider, LLMProviderError
from app.domain.processing import (
    AnswerMode,
    EmbeddingMatchColumnSelector,
    EmbeddingProviderError,
    FallbackColumnSelector,
    SerializedRowRetriever,
)
from app.domain.processing.filter_extraction import FilterExtractor
from app.domain.processing.llm_column_selector import LLMFunctionCallColumnSelector
from app.domain.processing.row_lookup import RowLookupAnswerer
from app.domain.retrieval import SemanticRetriever, TabularFirstRetriever, TabularRetriever
from app.domain.safety import (
    ContentModerationHandler,
    IntentClassificationHandler,
    IRateLimiter,
    LLMIntentClassifier,
    MessageRouter,
    ModerationProviderError,
    PipelineHandler,
    PromptInjectionHandler,
    RateLimiterError,
    RateLimitHandler,
    Rejection,
    RetrievalHandler,
    RuleIntentClassifier,
    SafetyPipelineRunner,
    SanitizationHandler,
    SchemaValidationHandler,
    build_message_router,
)
from app.domain.users.entities import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api", tags=["chat"])


class ChatMessageRequest(BaseModel):
    """Request body for sending a message."""

    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1)]


class SourceTableResponse(BaseModel):
    """The part of a spreadsheet an answer comes from.

    `sheet` is `null` for a CSV file. `columns` leaves out those only used to filter
    rows, and is empty if whole rows were counted.
    """

    sheet: str | None
    columns: list[str]


class SourceResponse(BaseModel):
    """A chunk the model was given; `number` is the `n` of the answer's `[n]` markers.

    `table` is `null` if the source isn't a spreadsheet, or if the answer was stored
    before the field existed.
    """

    number: int
    cited: bool
    document_id: UUID
    chunk_id: UUID
    source: str
    page: int | None
    score: float
    table: SourceTableResponse | None = None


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

    @classmethod
    def for_conversation(cls, conversation_id: UUID) -> AnswerFailedResponse:
        return cls(
            detail="The answer could not be generated. Please try again.",
            conversation_id=conversation_id,
        )


class MessageRejectedResponse(BaseModel):
    """Body of a 400, 402 or 429: the safety pipeline refused the message.

    `detail` is for the user, and `code` a stable name such as `prompt_injection`.
    """

    detail: str
    code: str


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


def _not_configured(exc: Exception) -> HTTPException:
    logger.error("Chat is not configured: %s", exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="Chat is not available"
    )


async def get_llm_provider(
    llm_provider_factory: LLMProviderFactory = Depends(get_llm_provider_factory),
    current_user: User = Depends(get_current_user),
    quotas: QuotaService = Depends(get_quota_service),
) -> ILLMProvider:
    """Resolve the active `ILLMProvider`, once for everything in a request that needs it.

    Everything must use this one: its calls count towards the token quota of the
    user's organization.

    Raises:
        fastapi.HTTPException: 503 if it has no credentials.
    """
    try:
        provider = await llm_provider_factory.get()
    except LLMProviderError as exc:
        raise _not_configured(exc) from exc
    return MeteredLLMProvider(provider, partial(quotas.add_tokens, org_id_for(current_user)))


async def get_generation_chain_builder(
    embedding_provider_factory: EmbeddingProviderFactory = Depends(get_embedding_provider_factory),
    vector_store_factory: VectorStoreFactory = Depends(get_vector_store_factory),
    llm_provider: ILLMProvider = Depends(get_llm_provider),
    repository_factory: RepositoryFactory = Depends(get_repository_factory),
) -> GenerationChainBuilder:
    """Set up the chain with the active providers.

    Raises:
        fastapi.HTTPException: 503 if a provider has no credentials. This
            happens before anything of the request is stored.
    """
    try:
        embedding_provider = await embedding_provider_factory.get()
        vector_store = await vector_store_factory.get()
    except EmbeddingProviderError as exc:
        raise _not_configured(exc) from exc
    tabular_store = await repository_factory.get_tabular_store()
    tabular = TabularRetriever(
        await repository_factory.get_document_repository(),
        await repository_factory.get_tabular_profile_repository(),
        FallbackColumnSelector(
            [
                EmbeddingMatchColumnSelector(embedding_provider),
                LLMFunctionCallColumnSelector(llm_provider),
            ]
        ),
        {
            AnswerMode.ANALYTICAL: RowLookupAnswerer(tabular_store, FilterExtractor(llm_provider)),
            AnswerMode.DESCRIPTIVE: SerializedRowRetriever(
                tabular_store, embedding_provider, vector_store
            ),
        },
    )
    retriever = TabularFirstRetriever(tabular, SemanticRetriever(embedding_provider, vector_store))
    return GenerationChainBuilder(retriever, llm_provider).with_citations()


def get_pii_masking_handler() -> PipelineHandler:
    """Build the `PiiMaskingHandler`.

    Imported here because it loads spaCy, whose native libraries some systems block:
    only chat is unavailable then, not the whole backend. The first import takes
    seconds, but FastAPI calls a dependency that isn't async in a thread.

    Raises:
        fastapi.HTTPException: 503 if it can't be loaded. No message may pass unmasked.
    """
    try:
        from app.domain.safety.pii_masking import PiiMaskingHandler
    except ImportError as exc:
        raise _not_configured(exc) from exc
    return PiiMaskingHandler()


async def get_safety_pipeline(
    pii_masking_handler: PipelineHandler = Depends(get_pii_masking_handler),
    moderation_provider_factory: ModerationProviderFactory = Depends(
        get_moderation_provider_factory
    ),
    rate_limiter: IRateLimiter = Depends(get_rate_limiter),
    quotas: QuotaService = Depends(get_quota_service),
    llm_provider: ILLMProvider = Depends(get_llm_provider),
    config_service: ConfigService = Depends(get_config_service),
) -> SafetyPipelineRunner:
    """Set up every check of an inbound message, in the order of plan §4.6.

    The order matters for security: whatever sends the text elsewhere, which is
    moderation and the LLM, comes after PII masking. The token quota comes before
    the first use of the LLM, and after the rate limit, which also protects its check.

    Raises:
        fastapi.HTTPException: 503 if the moderation provider has no credentials.
    """
    section = {
        **config_service.default_section("safety"),
        **await config_service.get("safety"),
    }
    max_length = int(section["max_message_length"])
    try:
        moderation_provider = await moderation_provider_factory.get()
    except ModerationProviderError as exc:
        raise _not_configured(exc) from exc
    return SafetyPipelineRunner(
        [
            SchemaValidationHandler(max_length),
            SanitizationHandler(max_length),
            pii_masking_handler,
            PromptInjectionHandler(),
            ContentModerationHandler(moderation_provider),
            RateLimitHandler(rate_limiter),
            TokenQuotaHandler(quotas),
            IntentClassificationHandler(
                [RuleIntentClassifier(), LLMIntentClassifier(llm_provider)]
            ),
        ]
    )


def get_message_router(
    chain_builder: GenerationChainBuilder = Depends(get_generation_chain_builder),
    llm_provider: ILLMProvider = Depends(get_llm_provider),
) -> MessageRouter:
    """Build the router from a checked message's intent to what answers it."""
    retrieval = RetrievalHandler(chain_builder.build(), chain_builder.build_streaming())
    return build_message_router(retrieval, llm_provider)


async def get_chat_service(
    repository: IConversationRepository = Depends(get_conversation_repository),
    pipeline: SafetyPipelineRunner = Depends(get_safety_pipeline),
    message_router: MessageRouter = Depends(get_message_router),
    config_service: ConfigService = Depends(get_config_service),
) -> ChatService:
    """Build the `ChatService` with the configured `retrieval.top_k`."""
    section = {
        **config_service.default_section("retrieval"),
        **await config_service.get("retrieval"),
    }
    return ChatService(repository, pipeline, message_router, int(section["top_k"]))


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Conversation not found")


#: By rejection code. The others, also those of handlers added later, are a 400: the
#: message itself is the problem, and sending it again doesn't help.
_REJECTION_STATUSES = {
    "rate_limited": status.HTTP_429_TOO_MANY_REQUESTS,
    QUOTA_EXCEEDED: status.HTTP_402_PAYMENT_REQUIRED,
}


def _rejected(rejection: Rejection) -> JSONResponse:
    body = MessageRejectedResponse(detail=rejection.message, code=rejection.code)
    return JSONResponse(
        body.model_dump(),
        _REJECTION_STATUSES.get(rejection.code, status.HTTP_400_BAD_REQUEST),
    )


def _check_failed(exc: ModerationProviderError | RateLimiterError) -> HTTPException:
    logger.error("A message could not be checked: %s", exc)
    return HTTPException(
        status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
        detail="Your message could not be checked. Please try again.",
    )


async def _answer(
    chat_service: ChatService, user: User, text: str, conversation_id: UUID | None
) -> ChatMessageResponse | JSONResponse:
    try:
        answer = await chat_service.send_message(org_id_for(user), user.id, text, conversation_id)
    except ConversationNotFoundError as exc:
        raise _not_found() from exc
    except MessageRejectedError as exc:
        return _rejected(exc.rejection)
    except (ModerationProviderError, RateLimiterError) as exc:
        raise _check_failed(exc) from exc
    except QuotaCheckError as exc:
        raise quota_check_failed(exc) from exc
    except AnswerGenerationError as exc:
        body = AnswerFailedResponse.for_conversation(exc.conversation_id)
        return JSONResponse(body.model_dump(mode="json"), status.HTTP_502_BAD_GATEWAY)
    return _answer_response(answer)


def _answer_response(answer: Message) -> ChatMessageResponse:
    return ChatMessageResponse(
        conversation_id=answer.conversation_id, message=MessageResponse.from_domain(answer)
    )


class _EventStreamResponse(StreamingResponse):
    """A `text/event-stream` response that closes its events when it ends early.

    Without this, a disconnect during a write to the client would leave the
    generator suspended, and the LLM call running until it is garbage collected.
    """

    media_type = "text/event-stream"

    def __init__(self, events: AsyncGenerator[str, None]) -> None:
        # Keep caches, compression and nginx from holding events back.
        headers = {"Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"}
        super().__init__(events, headers=headers)
        self._events = events

    async def stream_response(self, send: Send) -> None:
        async with aclosing(self._events):
            await super().stream_response(send)


def _event(name: str, data: BaseModel | dict[str, str]) -> str:
    """Format a server-sent event. The JSON is ASCII and on one line."""
    body = data.model_dump(mode="json") if isinstance(data, BaseModel) else data
    return f"event: {name}\ndata: {json.dumps(body)}\n\n"


async def _events(stream: AnswerStream) -> AsyncGenerator[str, None]:
    """Yield `conversation`, any number of `delta`, then `done` or `error`."""
    conversation_id = stream.conversation_id
    yield _event("conversation", {"conversation_id": str(conversation_id)})
    try:
        async with aclosing(stream.pieces) as pieces:
            async for piece in pieces:
                if isinstance(piece, Message):
                    yield _event("done", _answer_response(piece))
                else:
                    yield _event("delta", {"text": piece})
        return
    except (AnswerGenerationError, ConversationNotFoundError) as exc:
        logger.info("Answer stream failed: %s", exc)
    except Exception:
        # The status is already sent, so this can't become a 500 any more.
        logger.exception("Answer stream in conversation %s failed", conversation_id)
    yield _event("error", AnswerFailedResponse.for_conversation(conversation_id))


async def _stream_answer(
    chat_service: ChatService, user: User, text: str, conversation_id: UUID | None
) -> Response:
    """Check the message before the stream starts, so that a refusal has its own status."""
    try:
        stream = await chat_service.stream_message(
            org_id_for(user), user.id, text, conversation_id
        )
    except ConversationNotFoundError as exc:
        raise _not_found() from exc
    except MessageRejectedError as exc:
        return _rejected(exc.rejection)
    except (ModerationProviderError, RateLimiterError) as exc:
        raise _check_failed(exc) from exc
    except QuotaCheckError as exc:
        raise quota_check_failed(exc) from exc
    return _EventStreamResponse(_events(stream))


_REJECTION_RESPONSES: dict[int | str, dict[str, Any]] = {
    status.HTTP_400_BAD_REQUEST: {"model": MessageRejectedResponse},
    status.HTTP_402_PAYMENT_REQUIRED: {"model": MessageRejectedResponse},
    status.HTTP_429_TOO_MANY_REQUESTS: {"model": MessageRejectedResponse},
}
_ANSWER_RESPONSES: dict[int | str, dict[str, Any]] = {
    **_REJECTION_RESPONSES,
    status.HTTP_502_BAD_GATEWAY: {"model": AnswerFailedResponse},
}


# The plan's optional path segment, `/chat/{conversation_id?}/message`, takes two routes.
@router.post(
    "/chat/message",
    response_model=ChatMessageResponse,
    status_code=status.HTTP_201_CREATED,
    responses=_ANSWER_RESPONSES,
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
    responses=_ANSWER_RESPONSES,
)
async def send_message(
    conversation_id: UUID,
    body: ChatMessageRequest,
    current_user: User = Depends(get_current_user),
    chat_service: ChatService = Depends(get_chat_service),
) -> ChatMessageResponse | JSONResponse:
    """Answer a message in one of the caller's conversations."""
    return await _answer(chat_service, current_user, body.message, conversation_id)


_STREAM_RESPONSES: dict[int | str, dict[str, Any]] = {
    **_REJECTION_RESPONSES,
    status.HTTP_200_OK: {
        "description": (
            "Server-sent events with JSON data: `conversation` {conversation_id}, then `delta` "
            "{text} for each piece of raw Markdown, then either `done` (the body of the "
            "non-streaming endpoint's 201, whose message replaces the deltas) or `error` (the "
            "body of its 502)."
        ),
        "content": {"text/event-stream": {"schema": {"type": "string"}}},
    }
}


@router.post("/chat/message/stream", response_class=StreamingResponse, responses=_STREAM_RESPONSES)
async def start_conversation_streaming(
    body: ChatMessageRequest,
    current_user: User = Depends(get_current_user),
    chat_service: ChatService = Depends(get_chat_service),
) -> Response:
    """Stream the answer to the first message of a new conversation."""
    return await _stream_answer(chat_service, current_user, body.message, None)


@router.post(
    "/chat/{conversation_id}/message/stream",
    response_class=StreamingResponse,
    responses=_STREAM_RESPONSES,
)
async def send_message_streaming(
    conversation_id: UUID,
    body: ChatMessageRequest,
    current_user: User = Depends(get_current_user),
    chat_service: ChatService = Depends(get_chat_service),
) -> Response:
    """Stream the answer to a message in one of the caller's conversations."""
    return await _stream_answer(chat_service, current_user, body.message, conversation_id)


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
