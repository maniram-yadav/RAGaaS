"""`ChatService` and `ConversationService` over an in-memory repository (STORY-023, STORY-044)."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from uuid import UUID, uuid4

import pytest

from app.domain.chat import (
    AnswerGenerationError,
    ChatService,
    Conversation,
    ConversationNotFoundError,
    ConversationService,
    Message,
    MessageRejectedError,
    MessageRole,
)
from app.domain.generation import (
    Citation,
    GeneratedAnswer,
    GenerationRequest,
    InvalidMarkdownError,
    LLMProviderError,
)
from app.domain.processing import (
    ChunkFilter,
    EmbeddingProviderError,
    TabularAnswer,
    VectorStoreError,
)
from app.domain.retrieval import RetrievedChunk, TableResult
from app.domain.safety import (
    Intent,
    IntentHandler,
    MessageContext,
    MessageRouter,
    PipelineHandler,
    Rejection,
    SafetyPipelineRunner,
)
from tests.fakes import InMemoryConversationRepository

ORG, USER = "org-1", uuid4()
REPORT = RetrievedChunk(uuid4(), uuid4(), "Revenue grew.", "report.pdf", 3, 0.9)
NOTES = RetrievedChunk(uuid4(), uuid4(), "Unrelated.", "notes.txt", None, 0.4)
ANSWER = GeneratedAnswer("It grew [1].", (REPORT, NOTES), (Citation(1, REPORT),), tokens_used=150)


class FakeCheck(PipelineHandler):
    """Lets a message through as a document question, unless told otherwise."""

    def __init__(self) -> None:
        self.intent: str | None = Intent.QA_DOCUMENT.value
        self.rejection: Rejection | None = None
        self.error: Exception | None = None
        self.seen: list[MessageContext] = []

    async def handle(self, context: MessageContext) -> MessageContext:
        self.seen.append(context)
        if self.error is not None:
            raise self.error
        # A new context, as a handler may return one.
        return MessageContext(
            context.org_id,
            context.user_id,
            context.text.replace("hunter2", "***MASKED***"),
            self.intent,
            [{"category": "password", "count": 1}] if "hunter2" in context.text else [],
            self.rejection,
        )


class FakeChain(IntentHandler):
    """Records requests and returns `result`, or raises it if it is an error."""

    def __init__(self, result: GeneratedAnswer | Exception = ANSWER) -> None:
        self.result = result
        self.requests: list[GenerationRequest] = []

    async def answer(self, request: GenerationRequest) -> GeneratedAnswer:
        self.requests.append(request)
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


def _service(
    repository: InMemoryConversationRepository,
    check: PipelineHandler,
    handler: IntentHandler,
    **others: IntentHandler,
) -> ChatService:
    """A service whose messages go to `handler`, except for the intents in `others`."""
    router = MessageRouter({intent: others.get(intent.value, handler) for intent in Intent})
    return ChatService(repository, SafetyPipelineRunner([check]), router, top_k=7)


@pytest.fixture
def repository() -> InMemoryConversationRepository:
    return InMemoryConversationRepository()


@pytest.fixture
def chain() -> FakeChain:
    return FakeChain()


@pytest.fixture
def check() -> FakeCheck:
    return FakeCheck()


@pytest.fixture
def service(
    repository: InMemoryConversationRepository, check: FakeCheck, chain: FakeChain
) -> ChatService:
    return _service(repository, check, chain)


async def test_first_message_starts_a_conversation_and_stores_both_turns(
    service: ChatService, repository: InMemoryConversationRepository, chain: FakeChain
) -> None:
    answer = await service.send_message(ORG, USER, "How did revenue do?")

    [conversation] = repository.conversations.values()
    assert (conversation.org_id, conversation.user_id) == (ORG, USER)
    assert conversation.title == "How did revenue do?"
    question, stored_answer = repository.messages[conversation.id]
    assert (question.role, question.content_markdown) == (MessageRole.USER, "How did revenue do?")
    assert (question.tokens_used, question.latency_ms, question.sources_json) == (None, None, None)
    assert stored_answer == answer
    assert (answer.role, answer.content_markdown) == (MessageRole.ASSISTANT, "It grew [1].")
    assert answer.tokens_used == 150
    assert answer.latency_ms is not None and answer.latency_ms >= 0
    assert chain.requests == [
        GenerationRequest("How did revenue do?", ChunkFilter(org_id=ORG), top_k=7)
    ]


async def test_every_source_is_stored_and_the_cited_ones_are_marked(service: ChatService) -> None:
    answer = await service.send_message(ORG, USER, "Q")

    assert answer.sources_json == [
        {
            "number": 1,
            "cited": True,
            "document_id": str(REPORT.document_id),
            "chunk_id": str(REPORT.chunk_id),
            "source": "report.pdf",
            "page": 3,
            "score": 0.9,
            "table": None,
        },
        {
            "number": 2,
            "cited": False,
            "document_id": str(NOTES.document_id),
            "chunk_id": str(NOTES.chunk_id),
            "source": "notes.txt",
            "page": None,
            "score": 0.4,
            "table": None,
        },
    ]


@pytest.mark.parametrize("sheet", ["Orders", None])
async def test_a_source_from_a_spreadsheet_names_its_sheet_and_columns(
    service: ChatService, chain: FakeChain, sheet: str | None
) -> None:
    found = TabularAnswer(
        sheet, ("Region", "Revenue"), row_count=2, value=3, source_columns=("Revenue",)
    )
    result = TableResult(uuid4(), uuid4(), "3", "orders.xlsx", None, 0.9, found)
    chain.result = GeneratedAnswer("It is 3 [1].", (result,), (Citation(1, result),))

    answer = await service.send_message(ORG, USER, "Q")

    [source] = answer.sources_json or []
    assert source["table"] == {"sheet": sheet, "columns": ["Revenue"]}


async def test_unknown_usage_and_no_sources_are_stored_as_such(
    service: ChatService, chain: FakeChain
) -> None:
    chain.result = GeneratedAnswer("I don't know.", ())

    answer = await service.send_message(ORG, USER, "Q")

    assert answer.tokens_used is None
    assert answer.sources_json == []


async def test_a_follow_up_is_added_to_the_same_conversation(
    service: ChatService, repository: InMemoryConversationRepository
) -> None:
    first = await service.send_message(ORG, USER, "One")
    second = await service.send_message(ORG, USER, "Two", first.conversation_id)

    assert second.conversation_id == first.conversation_id
    [conversation] = repository.conversations.values()
    assert conversation.title == "One"
    contents = [message.content_markdown for message in repository.messages[conversation.id]]
    assert contents == ["One", "It grew [1].", "Two", "It grew [1]."]


@pytest.mark.parametrize(
    "error",
    [
        EmbeddingProviderError("down"),
        VectorStoreError("down"),
        LLMProviderError("down"),
        InvalidMarkdownError("empty"),
    ],
)
async def test_a_failed_answer_keeps_the_question_and_stores_no_answer(
    service: ChatService,
    repository: InMemoryConversationRepository,
    chain: FakeChain,
    error: Exception,
) -> None:
    chain.result = error

    with pytest.raises(AnswerGenerationError) as caught:
        await service.send_message(ORG, USER, "Q")

    assert caught.value.__cause__ is error
    [message] = repository.messages[caught.value.conversation_id]
    assert (message.role, message.content_markdown) == (MessageRole.USER, "Q")

    chain.result = ANSWER
    retried = await service.send_message(ORG, USER, "Q", caught.value.conversation_id)
    assert retried.conversation_id == caught.value.conversation_id


@pytest.mark.parametrize(
    ("question", "title"),
    [
        ("  What\n\nis\tRAG? ", "What is RAG?"),
        ("x" * 80, "x" * 80),
        ("x" * 81, "x" * 79 + "…"),
        ("word " * 200, ("word " * 16)[:79].rstrip() + "…"),
    ],
)
async def test_the_title_is_the_shortened_question(
    service: ChatService,
    repository: InMemoryConversationRepository,
    question: str,
    title: str,
) -> None:
    await service.send_message(ORG, USER, question)

    [conversation] = repository.conversations.values()
    assert conversation.title == title
    assert len(conversation.title) <= 80


@pytest.mark.parametrize(("org_id", "user_id"), [(ORG, uuid4()), ("org-2", USER)])
async def test_a_conversation_is_private_to_its_user_and_org(
    service: ChatService,
    repository: InMemoryConversationRepository,
    chain: FakeChain,
    org_id: str,
    user_id: UUID,
) -> None:
    conversation = await repository.create_conversation(Conversation(ORG, USER, "Private"))
    await repository.add_message(ORG, Message(conversation.id, MessageRole.USER, "secret"))
    conversations = ConversationService(repository)

    with pytest.raises(ConversationNotFoundError):
        await service.send_message(org_id, user_id, "Q", conversation.id)
    with pytest.raises(ConversationNotFoundError):
        await conversations.get_conversation(org_id, user_id, conversation.id)
    with pytest.raises(ConversationNotFoundError):
        await conversations.delete_conversation(org_id, user_id, conversation.id)
    assert await conversations.list_conversations(org_id, user_id) == []

    assert chain.requests == []
    history = await conversations.get_conversation(ORG, USER, conversation.id)
    assert [message.content_markdown for message in history.messages] == ["secret"]


async def test_deleting_removes_the_conversation(
    service: ChatService, repository: InMemoryConversationRepository
) -> None:
    answer = await service.send_message(ORG, USER, "Q")
    conversations = ConversationService(repository)

    await conversations.delete_conversation(ORG, USER, answer.conversation_id)

    with pytest.raises(ConversationNotFoundError):
        await conversations.get_conversation(ORG, USER, answer.conversation_id)


def _streaming_service(
    repository: InMemoryConversationRepository, *pieces: str | GeneratedAnswer | Exception
) -> ChatService:
    class Streaming(FakeChain):
        async def stream(
            self, request: GenerationRequest
        ) -> AsyncGenerator[str | GeneratedAnswer, None]:
            assert request == GenerationRequest("Q", ChunkFilter(org_id=ORG), top_k=7)
            for piece in pieces:
                if isinstance(piece, Exception):
                    raise piece
                yield piece

    return _service(repository, FakeCheck(), Streaming())


async def test_a_streamed_answer_ends_with_the_stored_message(
    repository: InMemoryConversationRepository,
) -> None:
    service = _streaming_service(repository, "It ", "grew [1].", ANSWER)

    stream = await service.stream_message(ORG, USER, "Q")

    messages = repository.messages[stream.conversation_id]
    assert [(m.role, m.content_markdown) for m in messages] == [(MessageRole.USER, "Q")]
    *pieces, answer = [piece async for piece in stream.pieces]
    assert pieces == ["It ", "grew [1]."]
    assert isinstance(answer, Message)
    assert messages[1:] == [answer]
    assert (answer.role, answer.content_markdown) == (MessageRole.ASSISTANT, "It grew [1].")
    assert answer.tokens_used == 150
    assert answer.latency_ms is not None
    assert [source["cited"] for source in answer.sources_json or []] == [True, False]

    follow_up = await service.stream_message(ORG, USER, "Q", stream.conversation_id)
    assert follow_up.conversation_id == stream.conversation_id


@pytest.mark.parametrize("error", [EmbeddingProviderError("down"), LLMProviderError("down")])
async def test_a_failed_stream_keeps_the_question_and_stores_no_answer(
    repository: InMemoryConversationRepository, error: Exception
) -> None:
    stream = await _streaming_service(repository, "Half", error).stream_message(ORG, USER, "Q")

    with pytest.raises(AnswerGenerationError) as caught:
        async for _ in stream.pieces:
            pass

    assert caught.value.__cause__ is error
    assert caught.value.conversation_id == stream.conversation_id
    [message] = repository.messages[stream.conversation_id]
    assert message.role is MessageRole.USER


async def test_closing_a_stream_early_stores_no_answer(
    repository: InMemoryConversationRepository,
) -> None:
    stream = await _streaming_service(repository, "Half", ANSWER).stream_message(ORG, USER, "Q")
    assert await anext(stream.pieces) == "Half"

    await stream.pieces.aclose()

    assert len(repository.messages[stream.conversation_id]) == 1


async def test_streaming_into_another_users_conversation_fails_before_anything_is_stored(
    repository: InMemoryConversationRepository,
) -> None:
    conversation = await repository.create_conversation(Conversation(ORG, uuid4(), "Private"))

    with pytest.raises(ConversationNotFoundError):
        await _streaming_service(repository).stream_message(ORG, USER, "Q", conversation.id)

    assert repository.messages[conversation.id] == []


Send = Callable[..., Awaitable[object]]


@pytest.fixture(params=["send_message", "stream_message"])
def send(request: pytest.FixtureRequest, service: ChatService) -> Send:
    """Both ways to send a message. A streamed answer isn't read."""
    method: Send = getattr(service, request.param)
    return method


async def test_only_the_checked_text_is_stored_and_used(
    service: ChatService,
    repository: InMemoryConversationRepository,
    check: FakeCheck,
    chain: FakeChain,
) -> None:
    answer = await service.send_message(ORG, USER, "Is my password hunter2 safe?")
    stream = await service.stream_message(ORG, USER, "Is hunter2 safe?", answer.conversation_id)
    assert [piece async for piece in stream.pieces][-1]

    masked = ["Is my password ***MASKED*** safe?", "Is ***MASKED*** safe?"]
    assert [request.question for request in chain.requests] == masked
    [conversation] = repository.conversations.values()
    assert conversation.title == masked[0]
    messages = repository.messages[conversation.id]
    questions, answers = messages[::2], messages[1::2]
    assert [m.content_markdown for m in questions] == masked
    assert "hunter2" not in repr((conversation, messages, chain.requests))
    for question in questions:
        assert question.intent == "qa_document"
        assert question.masked_entities_json == [{"category": "password", "count": 1}]
    assert [(m.intent, m.masked_entities_json) for m in answers] == [(None, None)] * 2
    assert [(c.org_id, c.user_id) for c in check.seen] == [(ORG, USER)] * 2


async def test_the_intent_decides_what_answers(
    repository: InMemoryConversationRepository, check: FakeCheck, chain: FakeChain
) -> None:
    small_talk = FakeChain(GeneratedAnswer("Hello!", ()))
    service = _service(repository, check, chain, chitchat=small_talk)
    check.intent = "chitchat"

    answer = await service.send_message(ORG, USER, "Hi")
    stream = await service.stream_message(ORG, USER, "Hi", answer.conversation_id)
    [streamed] = [piece async for piece in stream.pieces]

    assert isinstance(streamed, Message)
    assert (answer.content_markdown, streamed.content_markdown) == ("Hello!", "Hello!")
    assert (len(small_talk.requests), chain.requests) == (2, [])
    assert repository.messages[answer.conversation_id][0].intent == "chitchat"


async def test_a_rejected_message_is_neither_stored_nor_answered(
    send: Send,
    repository: InMemoryConversationRepository,
    check: FakeCheck,
    chain: FakeChain,
) -> None:
    conversation = await repository.create_conversation(Conversation(ORG, USER, "Mine"))
    check.rejection = Rejection("content_blocked", "No.")

    for conversation_id in (None, conversation.id):
        with pytest.raises(MessageRejectedError) as caught:
            await send(ORG, USER, "hunter2", conversation_id)
        assert caught.value.rejection == check.rejection
        assert "hunter2" not in str(caught.value)

    assert repository.messages == {conversation.id: []}
    assert chain.requests == []


async def test_a_failed_check_or_a_missing_intent_stores_nothing(
    send: Send,
    repository: InMemoryConversationRepository,
    check: FakeCheck,
    chain: FakeChain,
) -> None:
    check.intent = None
    with pytest.raises(ValueError, match="no Intent"):
        await send(ORG, USER, "Q")
    check.error = ConnectionError("down")
    with pytest.raises(ConnectionError):
        await send(ORG, USER, "Q")

    assert repository.conversations == {}
    assert chain.requests == []


async def test_a_foreign_conversation_is_refused_before_the_checks(
    send: Send, repository: InMemoryConversationRepository, check: FakeCheck
) -> None:
    """The checks can cost money and use up the rate limit."""
    conversation = await repository.create_conversation(Conversation(ORG, uuid4(), "Private"))

    with pytest.raises(ConversationNotFoundError):
        await send(ORG, USER, "Q", conversation.id)

    assert check.seen == []
