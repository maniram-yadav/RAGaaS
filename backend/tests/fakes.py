"""In-memory test doubles shared across test packages."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import operator
import re
from collections import defaultdict
from collections.abc import AsyncGenerator, Callable, Collection, Iterable, Mapping, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from app.domain.billing import (
    IPlanRepository,
    ISubscriptionRepository,
    ITokenUsage,
    IUploadLock,
    Plan,
    QuotaService,
    Subscription,
)
from app.domain.chat import (
    Conversation,
    ConversationHistory,
    ConversationNotFoundError,
    IConversationRepository,
    Message,
)
from app.domain.generation import ILLMProvider, LLMResponse
from app.domain.ingestion.entities import Document, DocumentStatus
from app.domain.ingestion.errors import DocumentNotFoundError
from app.domain.ingestion.repository import IDocumentRepository
from app.domain.processing import (
    AggregateFunction,
    Aggregation,
    ChunkFilter,
    DocumentChunk,
    FilterOperator,
    IEmbeddingProvider,
    ITabularProfileRepository,
    ITabularStore,
    IVectorStore,
    RowFilter,
    ScoredChunk,
    TabularColumnProfile,
    Vector,
)
from app.domain.safety import (
    ExhaustedLimit,
    IModerationProvider,
    IRateLimiter,
    MessageContext,
    ModerationResult,
    PipelineHandler,
)


def is_classification(prompt: str) -> bool:
    """Whether `prompt` is the one of intent classification, which precedes the answer's."""
    return prompt.startswith("Classify a message")


class FakeModerationProvider(IModerationProvider):
    """Blocks nothing, unless `blocked` names categories. Records the texts it gets."""

    def __init__(self) -> None:
        self.blocked: tuple[str, ...] = ()
        self.error: Exception | None = None
        self.texts: list[str] = []

    async def check(self, text: str) -> ModerationResult:
        self.texts.append(text)
        if self.error is not None:
            raise self.error
        return ModerationResult(self.blocked)


class FakeRateLimiter(IRateLimiter):
    """Lets everything pass, unless `exhausted` is set. Records who asked."""

    def __init__(self) -> None:
        self.exhausted: ExhaustedLimit | None = None
        self.error: Exception | None = None
        self.calls: list[tuple[str, UUID]] = []

    async def acquire(self, org_id: str, user_id: UUID) -> ExhaustedLimit | None:
        self.calls.append((org_id, user_id))
        if self.error is not None:
            raise self.error
        return self.exhausted


class EmailMaskingHandler(PipelineHandler):
    """Stands in for `PiiMaskingHandler`, whose native libraries some systems block.

    It only knows e-mail addresses. The real one has its own unit tests, and runs in
    `tests/integration/chat`.
    """

    async def handle(self, context: MessageContext) -> MessageContext:
        context.text, count = re.subn(r"\S+@\S+\w", "***MASKED***", context.text)
        context.masked_entities = [{"category": "email", "count": count}] if count else []
        return context


class InMemoryDocumentRepository(IDocumentRepository):
    """`IDocumentRepository` that also records every status a document went through."""

    def __init__(self) -> None:
        self._documents: dict[UUID, Document] = {}
        self.status_history: dict[UUID, list[DocumentStatus]] = {}

    async def create(self, document: Document) -> Document:
        self._documents[document.id] = document
        self.status_history[document.id] = [document.status]
        return document

    async def get_by_id(self, document_id: UUID) -> Document | None:
        return self._documents.get(document_id)

    async def list_by_org(self, org_id: str) -> list[Document]:
        return [d for d in self._documents.values() if d.org_id == org_id]

    async def count_by_org(self, org_id: str) -> int:
        return len(await self.list_by_org(org_id))

    async def update_status(
        self, document_id: UUID, status: DocumentStatus, error_reason: str | None = None
    ) -> Document:
        current = self._documents.get(document_id)
        if current is None or (
            current.status is DocumentStatus.DELETING and status is not DocumentStatus.DELETING
        ):
            raise DocumentNotFoundError(document_id)
        updated = replace(current, status=status, error_reason=error_reason)
        self._documents[document_id] = updated
        self.status_history[document_id].append(status)
        return updated

    async def update_schema(
        self, document_id: UUID, org_id: str, schema_json: dict[str, Any]
    ) -> Document:
        current = self._documents.get(document_id)
        if (
            current is None
            or current.org_id != org_id
            or current.status is DocumentStatus.DELETING
        ):
            raise DocumentNotFoundError(document_id)
        updated = replace(current, schema_json=schema_json)
        self._documents[document_id] = updated
        return updated

    async def delete(self, document_id: UUID) -> None:
        if self._documents.pop(document_id, None) is None:
            raise DocumentNotFoundError(document_id)


class InMemoryTabularProfileRepository(ITabularProfileRepository):
    """`ITabularProfileRepository` checking documents against `documents`."""

    def __init__(self, documents: IDocumentRepository) -> None:
        self._documents = documents
        self._profiles: dict[UUID, list[TabularColumnProfile]] = {}

    async def bulk_create(
        self, document_id: UUID, org_id: str, profiles: Sequence[TabularColumnProfile]
    ) -> None:
        if any(profile.document_id != document_id for profile in profiles):
            raise ValueError(f"Every profile must belong to document {document_id}")
        document = await self._documents.get_by_id(document_id)
        if (
            document is None
            or document.org_id != org_id
            or document.status is DocumentStatus.DELETING
        ):
            raise DocumentNotFoundError(document_id)
        self._profiles[document_id] = list(profiles)

    async def get_by_document(
        self, document_id: UUID, org_id: str
    ) -> list[TabularColumnProfile]:
        document = await self._documents.get_by_id(document_id)
        if document is None or document.org_id != org_id:
            return []
        return list(self._profiles.get(document_id, []))


class InMemoryTabularStore(ITabularStore):
    """`ITabularStore` checking documents against `documents`."""

    def __init__(self, documents: IDocumentRepository) -> None:
        self._documents = documents
        self._rows: dict[tuple[UUID, str | None], list[dict[str, Any]]] = {}

    async def store_rows(
        self,
        document_id: UUID,
        org_id: str,
        table_name: str | None,
        rows: Iterable[Mapping[str, Any]],
    ) -> None:
        document = await self._documents.get_by_id(document_id)
        if (
            document is None
            or document.org_id != org_id
            or document.status is DocumentStatus.DELETING
        ):
            raise DocumentNotFoundError(document_id)
        self._rows[document_id, table_name] = [dict(row) for row in rows]

    async def query_rows(
        self,
        document_id: UUID,
        org_id: str,
        table_name: str | None,
        filters: Sequence[RowFilter] = (),
        aggregation: Aggregation | None = None,
    ) -> list[dict[str, Any]]:
        document = await self._documents.get_by_id(document_id)
        rows = (
            self._rows.get((document_id, table_name), [])
            if document is not None and document.org_id == org_id
            else []
        )
        rows = [row for row in rows if all(_matches(row, f) for f in filters)]
        if aggregation is None:
            return [dict(row) for row in rows]
        function, column = aggregation.function, aggregation.column
        cells = [row.get(column) for row in rows] if column is not None else rows
        if function is AggregateFunction.COUNT:
            return [{"count": sum(cell is not None for cell in cells)}]
        numbers = [cell for cell in cells if _kind(cell) == "number"]
        total = float(sum(Decimal(str(number)) for number in numbers)) if numbers else None
        if function is AggregateFunction.AVG and total is not None:
            total /= len(numbers)
        return [{function.value: total}]

    async def get_rows(
        self,
        document_id: UUID,
        org_id: str,
        table_name: str | None,
        row_indexes: Collection[int],
    ) -> dict[int, dict[str, Any]]:
        rows = await self.query_rows(document_id, org_id, table_name)
        return {index: rows[index] for index in row_indexes if 0 <= index < len(rows)}


def _kind(value: Any) -> str:
    if isinstance(value, bool) or value is None:
        return str(type(value))
    return "number" if isinstance(value, int | float) else "text"


def _matches(row: Mapping[str, Any], row_filter: RowFilter) -> bool:
    cell, value = row.get(row_filter.column), row_filter.value
    is_equal = _kind(cell) == _kind(value) and cell == value
    if row_filter.operator is FilterOperator.EQ:
        return is_equal
    if row_filter.operator is FilterOperator.NE:
        return not is_equal
    if _kind(cell) != _kind(value):
        return False
    return bool(getattr(operator, _OPERATOR_NAMES[row_filter.operator])(cell, value))


_OPERATOR_NAMES = {
    FilterOperator.LT: "lt",
    FilterOperator.LTE: "le",
    FilterOperator.GT: "gt",
    FilterOperator.GTE: "ge",
}


class InMemoryConversationRepository(IConversationRepository):
    """`IConversationRepository` isolating orgs, but not users, as the interface says."""

    def __init__(self) -> None:
        self.conversations: dict[UUID, Conversation] = {}
        self.messages: dict[UUID, list[Message]] = {}

    async def create_conversation(self, conversation: Conversation) -> Conversation:
        self.conversations[conversation.id] = conversation
        self.messages[conversation.id] = []
        return conversation

    async def add_message(self, org_id: str, message: Message) -> Message:
        conversation = self._find(org_id, message.conversation_id)
        if conversation is None:
            raise ConversationNotFoundError(message.conversation_id)
        conversation.updated_at = datetime.now(UTC)
        self.messages[conversation.id].append(message)
        return message

    async def get_conversation(
        self, org_id: str, conversation_id: UUID
    ) -> ConversationHistory | None:
        conversation = self._find(org_id, conversation_id)
        if conversation is None:
            return None
        return ConversationHistory(conversation, list(self.messages[conversation_id]))

    async def list_conversations(self, org_id: str, user_id: UUID) -> list[Conversation]:
        own = [
            c for c in self.conversations.values() if (c.org_id, c.user_id) == (org_id, user_id)
        ]
        return sorted(own, key=lambda c: c.updated_at, reverse=True)

    async def tokens_used_since(self, org_id: str, since: datetime) -> int:
        return sum(
            message.tokens_used or 0
            for conversation_id, messages in self.messages.items()
            if self.conversations[conversation_id].org_id == org_id
            for message in messages
            if message.created_at >= since
        )

    async def delete_conversation(self, org_id: str, conversation_id: UUID) -> None:
        if self._find(org_id, conversation_id) is None:
            raise ConversationNotFoundError(conversation_id)
        del self.conversations[conversation_id], self.messages[conversation_id]

    def _find(self, org_id: str, conversation_id: UUID) -> Conversation | None:
        conversation = self.conversations.get(conversation_id)
        return conversation if conversation and conversation.org_id == org_id else None


class InMemoryPlanRepository(IPlanRepository):
    """`IPlanRepository` with the plans in `stored`."""

    def __init__(self, *plans: Plan) -> None:
        self.stored = list(plans)

    async def list_all(self) -> list[Plan]:
        return sorted(self.stored, key=lambda plan: (plan.price_cents, plan.id))

    async def get(self, plan_id: UUID) -> Plan | None:
        return next((plan for plan in self.stored if plan.id == plan_id), None)

    async def add_if_missing(self, plan: Plan) -> bool:
        if await self.get(plan.id) is not None:
            return False
        self.stored.append(plan)
        return True


class InMemorySubscriptionRepository(ISubscriptionRepository):
    """`ISubscriptionRepository` that only reads what is put in `stored`."""

    def __init__(self, *subscriptions: Subscription) -> None:
        self.stored = list(subscriptions)

    async def list_by_org(self, org_id: str) -> list[Subscription]:
        return [s for s in self.stored if s.org_id == org_id]

    async def save(self, subscription: Subscription) -> Subscription:
        raise NotImplementedError

    async def get(self, org_id: str, subscription_id: UUID) -> Subscription | None:
        raise NotImplementedError

    async def get_by_provider_id(
        self, provider: str, provider_subscription_id: str
    ) -> Subscription | None:
        raise NotImplementedError

    async def delete(self, org_id: str, subscription_id: UUID) -> None:
        raise NotImplementedError


class InMemoryTokenUsage(ITokenUsage):
    """`ITokenUsage` with the counts in `counts`. Raises `error` if it is set."""

    def __init__(self) -> None:
        self.counts: dict[tuple[str, datetime], int] = {}
        self.error: Exception | None = None

    def _check(self) -> None:
        if self.error is not None:
            raise self.error

    async def get(self, org_id: str, month: datetime) -> int | None:
        self._check()
        return self.counts.get((org_id, month))

    async def start(self, org_id: str, month: datetime, tokens: int) -> int:
        self._check()
        return self.counts.setdefault((org_id, month), tokens)

    async def add(self, org_id: str, month: datetime, tokens: int) -> None:
        self._check()
        if (org_id, month) in self.counts:
            self.counts[org_id, month] += tokens


class InMemoryUploadLock(IUploadLock):
    """`IUploadLock` within one event loop."""

    def __init__(self) -> None:
        self._locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)

    @asynccontextmanager
    async def hold(self, org_id: str) -> AsyncGenerator[None, None]:
        async with self._locks[org_id]:
            yield


def no_quotas() -> QuotaService:
    """A `QuotaService` of a deployment without plans, which limits nothing."""
    return QuotaService(
        plans=InMemoryPlanRepository(),
        subscriptions=InMemorySubscriptionRepository(),
        documents=InMemoryDocumentRepository(),
        conversations=InMemoryConversationRepository(),
        token_usage=InMemoryTokenUsage(),
        upload_lock=InMemoryUploadLock(),
    )


class FakeEmbeddingProvider(IEmbeddingProvider):
    """Offline provider: equal texts get equal vectors, different texts different ones."""

    async def embed_documents(self, texts: list[str]) -> list[Vector]:
        return [self._embed(text) for text in texts]

    async def embed_query(self, text: str) -> Vector:
        return self._embed(text)

    @staticmethod
    def _embed(text: str) -> Vector:
        return [byte / 255 - 0.5 for byte in hashlib.sha256(text.encode()).digest()]


class WordEmbeddingProvider(IEmbeddingProvider):
    """Offline provider: texts are as similar as the words they share, whatever these mean."""

    async def embed_documents(self, texts: list[str]) -> list[Vector]:
        return [self._embed(text) for text in texts]

    async def embed_query(self, text: str) -> Vector:
        return self._embed(text)

    @staticmethod
    def _embed(text: str) -> Vector:
        vector = [0.0] * 4096
        for word in re.findall(r"\w+", text.lower()):
            digest = hashlib.sha256(word.encode()).digest()
            vector[int.from_bytes(digest[:4], "big") % len(vector)] += 1
        return vector


def _cosine(a: Vector, b: Vector) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True)) / (math.hypot(*a) * math.hypot(*b))


class InMemoryVectorStore(IVectorStore):
    """`IVectorStore` holding `(chunk, vector)` pairs by chunk id."""

    def __init__(self) -> None:
        self.stored: dict[UUID, tuple[DocumentChunk, Vector]] = {}

    def chunks_of(self, document_id: UUID) -> list[DocumentChunk]:
        chunks = [chunk for chunk, _ in self.stored.values() if chunk.document_id == document_id]
        return sorted(chunks, key=lambda chunk: chunk.index)

    async def upsert(self, chunks: list[DocumentChunk], vectors: list[Vector]) -> None:
        for chunk, vector in zip(chunks, vectors, strict=True):
            self.stored[chunk.id] = (chunk, vector)

    async def search(
        self, query_vector: Vector, top_k: int, filters: ChunkFilter
    ) -> list[ScoredChunk]:
        found = [
            ScoredChunk(chunk, _cosine(query_vector, vector))
            for chunk, vector in self.stored.values()
            if chunk.org_id == filters.org_id
            and filters.doc_id in (None, chunk.document_id)
            and filters.chunk_id in (None, chunk.id)
            and filters.source in (None, chunk.source)
            and filters.page in (None, chunk.page)
            and filters.kind in (None, chunk.kind)
            and filters.table_name in (None, chunk.row and chunk.row.table_name)
        ]
        return sorted(found, key=lambda result: result.score, reverse=True)[:top_k]

    async def delete(self, doc_id: UUID, org_id: str) -> None:
        self.stored = {
            chunk_id: (chunk, vector)
            for chunk_id, (chunk, vector) in self.stored.items()
            if (chunk.document_id, chunk.org_id) != (doc_id, org_id)
        }

    async def list_documents(self, org_id: str) -> dict[UUID, str]:
        return {
            chunk.document_id: chunk.source
            for chunk, _ in self.stored.values()
            if chunk.org_id == org_id
        }


class ColumnDescribingLLM(ILLMProvider):
    """Answers a column profiling prompt with `<column name> in <table name>` per column.

    It only knows what the prompt says, so a wrong prompt gives wrong descriptions.
    """

    def __init__(self) -> None:
        self.prompts: list[str] = []
        self.max_tokens: list[int | None] = []

    async def generate(
        self, prompt: str, *, temperature: float | None = None, max_tokens: int | None = None
    ) -> LLMResponse:
        self.prompts.append(prompt)
        self.max_tokens.append(max_tokens)
        (table,) = re.findall(r"^Table: (.+)$", prompt, re.MULTILINE)
        columns = re.findall(r"^(\d+)\. (\{.+\})$", prompt, re.MULTILINE)
        return LLMResponse(
            json.dumps(
                {number: f"{json.loads(line)['name']} in {table}" for number, line in columns}
            )
        )


class ColumnChoosingLLM(ILLMProvider):
    """Answers a column selection prompt with `choice`, given by table and column name.

    It looks the numbers up in the prompt, so a wrong prompt gives a wrong answer.
    """

    def __init__(self, choice: dict[str, Any] | None) -> None:
        self.choice = choice
        self.prompts: list[str] = []

    async def generate(
        self, prompt: str, *, temperature: float | None = None, max_tokens: int | None = None
    ) -> LLMResponse:
        self.prompts.append(prompt)
        if self.choice is None:
            raise AssertionError("The LLM must not be asked")
        label = "(no name)" if self.choice["table"] is None else json.dumps(self.choice["table"])
        tables = re.split(r"^Table (\d+): (.+)\n", prompt, flags=re.MULTILINE)[1:]
        ((table, columns),) = (
            (int(number), body)
            for number, name, body in zip(tables[::3], tables[1::3], tables[2::3], strict=True)
            if name == label
        )
        numbers = {
            json.loads(line)["name"]: int(number)
            for number, line in re.findall(r"^(\d+)\. (\{.+\})$", columns, re.MULTILINE)
        }
        function, column = self.choice["aggregation"] or ("none", None)
        return LLMResponse(
            json.dumps(
                {
                    "table": table,
                    "columns": [numbers[name] for name in self.choice["columns"]],
                    "mode": self.choice["mode"],
                    "aggregation": function,
                    "aggregation_column": column and numbers[column],
                    "sure": True,
                }
            )
        )


class ConditionReadingLLM(ILLMProvider):
    """Answers a filter extraction prompt with `replies`, one per call.

    A reply is a dict (`conditions` as `(text, column name, operator, value)`,
    `unsupported` texts, `irrelevant` words), a raw string, or an error to raise.
    It looks column numbers up in the prompt, so a wrong prompt gives a wrong answer.
    """

    def __init__(self, *replies: dict[str, Any] | str | Exception) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    async def generate(
        self, prompt: str, *, temperature: float | None = None, max_tokens: int | None = None
    ) -> LLMResponse:
        self.prompts.append(prompt)
        if not self.replies:
            raise AssertionError("The LLM must not be asked")
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        if isinstance(reply, str):
            return LLMResponse(reply)
        numbers = {
            json.loads(line)["name"]: int(number)
            for number, line in re.findall(r"^(\d+)\. (\{.+\})$", prompt, re.MULTILINE)
        }
        return LLMResponse(
            json.dumps(
                {
                    "conditions": [
                        {"text": t, "column": numbers[c], "operator": o, "value": v}
                        for t, c, o, v in reply.get("conditions", [])
                    ],
                    "unsupported": [
                        {"text": text, "reason": "Not possible."}
                        for text in reply.get("unsupported", [])
                    ],
                    "irrelevant": reply.get("irrelevant", []),
                }
            )
        )


class StreamingLLM(ILLMProvider):
    """Streams `pieces` one by one, raising any that is an error.

    Asked for the intent of a message, it says `qa_document`. `prompts` leaves that out.

    `may_continue` starts out set. Clear it to hold the stream after its first
    piece, as a model that is still generating would.
    """

    def __init__(self, *pieces: str | Exception, tokens_used: int | None = 150) -> None:
        self.pieces = pieces
        self.tokens_used = tokens_used
        self.prompts: list[str] = []
        self.may_continue = asyncio.Event()
        self.may_continue.set()
        self.completed = False
        self.stopped = asyncio.Event()

    async def generate(
        self, prompt: str, *, temperature: float | None = None, max_tokens: int | None = None
    ) -> LLMResponse:
        if is_classification(prompt):
            return LLMResponse("qa_document")
        raise NotImplementedError("A streamed answer must not use the blocking call")

    async def stream(
        self, prompt: str, *, temperature: float | None = None, max_tokens: int | None = None
    ) -> AsyncGenerator[str | LLMResponse, None]:
        self.prompts.append(prompt)
        text = ""
        try:
            for index, piece in enumerate(self.pieces):
                if index:
                    await self.may_continue.wait()
                if isinstance(piece, Exception):
                    raise piece
                text += piece
                yield piece
            self.completed = True
            yield LLMResponse(text, self.tokens_used)
        finally:
            self.stopped.set()


class RoutedChatLLM(ILLMProvider):
    """Plays every part of the LLM in chat, told apart by the prompt.

    `intent` is what it classifies every message as; the rules may decide before it is
    asked. `prompts` holds every prompt.
    """

    ANSWERS = {
        "Answer the question": "Revenue grew 12% [1].",
        "You are an assistant": "Hello! Ask me about your documents.",
        "A user asked an assistant about their account": "Please ask your administrator.",
    }

    def __init__(self) -> None:
        self.intent = "qa_document"
        self.prompts: list[str] = []

    async def generate(
        self, prompt: str, *, temperature: float | None = None, max_tokens: int | None = None
    ) -> LLMResponse:
        self.prompts.append(prompt)
        if is_classification(prompt):
            return LLMResponse(self.intent)
        [answer] = [text for start, text in self.ANSWERS.items() if prompt.startswith(start)]
        return LLMResponse(answer, tokens_used=42)


def parse_events(body: str) -> list[tuple[str, dict[str, Any]]]:
    """Parse a server-sent event stream strictly into `(event, data)` pairs."""
    assert body.endswith("\n\n"), "the last event is incomplete"
    events = []
    for block in body[:-2].split("\n\n"):
        event, data = block.split("\n")
        assert event.startswith("event: ") and data.startswith("data: ")
        events.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


class InMemoryRepositories:
    """Stands in for `RepositoryFactory` where chat looks for spreadsheets."""

    def __init__(self) -> None:
        self.documents = InMemoryDocumentRepository()
        self.profiles = InMemoryTabularProfileRepository(self.documents)
        self.store = InMemoryTabularStore(self.documents)

    async def get_document_repository(self) -> IDocumentRepository:
        return self.documents

    async def get_tabular_profile_repository(self) -> ITabularProfileRepository:
        return self.profiles

    async def get_tabular_store(self) -> ITabularStore:
        return self.store


class SpreadsheetChatLLM(ILLMProvider):
    """Plays every part an LLM has in answering from spreadsheets, told apart by the prompt.

    - `selection`: the reply of `ColumnChoosingLLM`, or `None` if no table fits.
    - `conditions`: the replies of `ConditionReadingLLM`, used up one by one.
    - `write`: turns the prompt for the final answer into its text.
    """

    def __init__(self) -> None:
        self.selection: dict[str, Any] | None = None
        self.conditions: list[dict[str, Any] | str | Exception] = []
        self.write: Callable[[str], str] = lambda prompt: "The sources do not say."
        self.answer_prompts: list[str] = []

    async def generate(
        self, prompt: str, *, temperature: float | None = None, max_tokens: int | None = None
    ) -> LLMResponse:
        if is_classification(prompt):
            return LLMResponse("qa_tabular")
        if prompt.startswith("Choose the columns"):
            if self.selection is None:
                nothing = {"table": None, "columns": [], "mode": "descriptive"}
                rest = {"aggregation": "none", "aggregation_column": None, "sure": True}
                return LLMResponse(json.dumps({**nothing, **rest}))
            return await ColumnChoosingLLM(self.selection).generate(prompt)
        if prompt.startswith("Extract the conditions"):
            if not self.conditions:
                raise AssertionError("The conditions must not be asked for")
            return await ConditionReadingLLM(self.conditions.pop(0)).generate(prompt)
        if not prompt.startswith("Answer the question"):
            return await ColumnDescribingLLM().generate(prompt)
        self.answer_prompts.append(prompt)
        return LLMResponse(self.write(prompt), tokens_used=77)
