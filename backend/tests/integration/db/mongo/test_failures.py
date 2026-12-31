"""What the MongoDB repositories do when something fails halfway.

They have no transactions (see `app.infrastructure.db.mongo.record_sets`), so the
states that a Postgres rollback rules out are produced here on purpose, against a
real MongoDB. The behavior shared with Postgres is in `tests/contract`.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Iterator
from datetime import timedelta
from itertools import count
from typing import Any
from uuid import UUID, uuid4

import pytest
from motor.motor_asyncio import AsyncIOMotorCollection
from pymongo.errors import AutoReconnect

from app.domain.chat import Conversation, ConversationNotFoundError, Message, MessageRole
from app.domain.ingestion import DocumentNotFoundError, DocumentStatus
from app.domain.processing import TabularColumnProfile
from app.infrastructure.db.mongo.connection import DOCUMENTS, MESSAGES, MongoConnection
from app.infrastructure.db.mongo.tabular_store import INSERT_BATCH_SIZE
from tests.contract.backends import ORG, MongoBackend, build_mongo_backend

Method = Callable[..., Awaitable[Any]]


@pytest.fixture
def backend(mongo_connection: MongoConnection) -> MongoBackend:
    return build_mongo_backend(mongo_connection)


@pytest.fixture
async def document_id(backend: MongoBackend) -> UUID:
    return (await backend.create_document()).id


@pytest.fixture
async def conversation(backend: MongoBackend) -> Conversation:
    return await backend.conversations.create_conversation(
        Conversation(org_id=ORG, user_id=await backend.create_user(), title="Leave")
    )


def _patch(
    patch: pytest.MonkeyPatch, method: str, collection: str, replacement: Callable[[Method], Method]
) -> None:
    """Replace `method` for one collection; `replacement` gets the original, bound."""
    original = getattr(AsyncIOMotorCollection, method)

    def _call(self: AsyncIOMotorCollection[Any], *args: Any, **kwargs: Any) -> Any:
        bound: Method = lambda *a, **kw: original(self, *a, **kw)  # noqa: E731
        chosen = replacement(bound) if self.name == collection else bound
        return chosen(*args, **kwargs)

    patch.setattr(AsyncIOMotorCollection, method, _call)


async def _record_sets(backend: MongoBackend, document_id: UUID) -> list[dict[str, Any]]:
    documents = await backend.connection.collection(DOCUMENTS)
    document = await documents.find_one({"_id": document_id})
    assert document is not None
    return document.get("record_sets", [])


def _endless_rows(under_way: asyncio.Event) -> Iterator[dict[str, Any]]:
    """Sets `under_way` once two batches have been stored."""
    for n in count():
        if n == 2 * INSERT_BATCH_SIZE + 1:
            under_way.set()
        yield {"n": n}


async def _killed_store(backend: MongoBackend, document_id: UUID) -> None:
    """A store whose worker dies after the first batch: no cleanup ever runs."""

    def rows() -> Iterator[dict[str, Any]]:
        yield from ({"dead": n} for n in range(INSERT_BATCH_SIZE))
        raise KeyboardInterrupt

    async def _no_cleanup(*_: Any) -> None:
        return None

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.infrastructure.db.mongo.record_sets.RecordSets._give_up", _no_cleanup)
        try:
            await backend.rows.store_rows(document_id, ORG, None, rows())
        except KeyboardInterrupt:
            pass
    assert await backend.count_rows(document_id) >= INSERT_BATCH_SIZE


async def test_rows_of_a_killed_run_are_never_read_and_go_with_the_next_run(
    backend: MongoBackend, document_id: UUID
) -> None:
    await backend.rows.store_rows(document_id, ORG, None, [{"n": 1}])

    await _killed_store(backend, document_id)

    assert await backend.rows.query_rows(document_id, ORG, None) == [{"n": 1}]
    await backend.rows.store_rows(document_id, ORG, None, [{"n": 2}])
    assert await backend.rows.query_rows(document_id, ORG, None) == [{"n": 2}]
    assert await backend.count_rows(document_id) == 1
    assert [entry["state"] for entry in await _record_sets(backend, document_id)] == ["current"]


async def test_rows_of_a_killed_run_go_with_the_document(
    backend: MongoBackend, document_id: UUID
) -> None:
    await _killed_store(backend, document_id)

    await backend.documents.delete(document_id)

    assert await backend.count_rows(document_id) == 0


async def test_a_published_run_is_kept_if_its_confirmation_is_lost(
    backend: MongoBackend, document_id: UUID
) -> None:
    await backend.rows.store_rows(document_id, ORG, None, [{"n": 1}])

    def _lose_answer(update: Method) -> Method:
        async def _update(*args: Any, **kwargs: Any) -> Any:
            await update(*args, **kwargs)
            raise AutoReconnect("connection closed")

        return _update

    with pytest.MonkeyPatch.context() as patch:
        _patch(patch, "find_one_and_update", DOCUMENTS, _lose_answer)
        with pytest.raises(AutoReconnect):
            await backend.rows.store_rows(document_id, ORG, None, [{"n": 2}])

    # It counts as failed, so it is retried; until then there must be rows.
    assert await backend.rows.query_rows(document_id, ORG, None) == [{"n": 2}]
    await backend.rows.store_rows(document_id, ORG, None, [{"n": 2}])
    assert await backend.count_rows(document_id) == 1


async def test_a_cancelled_run_cleans_up(backend: MongoBackend, document_id: UUID) -> None:
    await backend.rows.store_rows(document_id, ORG, None, [{"n": 1}])
    under_way = asyncio.Event()
    rows = _endless_rows(under_way)

    storing = asyncio.create_task(backend.rows.store_rows(document_id, ORG, None, rows))
    async with asyncio.timeout(60):
        await under_way.wait()
    storing.cancel()
    with pytest.raises(asyncio.CancelledError):
        await storing

    assert await backend.rows.query_rows(document_id, ORG, None) == [{"n": 1}]
    assert len(await _record_sets(backend, document_id)) == 1


async def test_a_run_overtaken_by_another_gives_up_quietly(
    backend: MongoBackend, document_id: UUID
) -> None:
    under_way = asyncio.Event()
    rows = _endless_rows(under_way)  # Only ends by being overtaken.

    slow = asyncio.create_task(backend.rows.store_rows(document_id, ORG, None, rows))
    async with asyncio.timeout(60):
        await under_way.wait()
        await backend.rows.store_rows(document_id, ORG, "Other", [{"n": 0}])
        assert not slow.done()
        await backend.rows.store_rows(document_id, ORG, None, [{"n": 1}])
        await slow

    assert await backend.rows.query_rows(document_id, ORG, None) == [{"n": 1}]
    assert await backend.count_rows(document_id) == 2


async def test_a_document_delete_that_failed_halfway_can_be_repeated(
    backend: MongoBackend, document_id: UUID
) -> None:
    profile = TabularColumnProfile(document_id, None, "n", "integer", "A number", [1])
    await backend.profiles.bulk_create(document_id, ORG, [profile])
    await backend.rows.store_rows(document_id, ORG, None, [{"n": 1}])

    def _fail(_: Method) -> Method:
        async def _raise(*args: Any, **kwargs: Any) -> Any:
            raise AutoReconnect("connection closed")

        return _raise

    with pytest.MonkeyPatch.context() as patch:
        _patch(patch, "delete_many", "tabular_rows", _fail)
        with pytest.raises(AutoReconnect):
            await backend.documents.delete(document_id)

    # Still listed, so that the user can repeat the request, but final.
    (listed,) = await backend.documents.list_by_org(ORG)
    assert (listed.id, listed.status) == (document_id, DocumentStatus.DELETING)
    assert await backend.rows.query_rows(document_id, ORG, None) == []
    with pytest.raises(DocumentNotFoundError):
        await backend.rows.store_rows(document_id, ORG, None, [{"n": 2}])

    await backend.documents.delete(document_id)

    assert await backend.documents.list_by_org(ORG) == []
    assert await backend.count_rows(document_id) == await backend.count_profiles(document_id) == 0


async def test_a_conversation_delete_that_failed_halfway_can_be_repeated(
    backend: MongoBackend, conversation: Conversation
) -> None:
    message = Message(conversation.id, MessageRole.USER, "Hi")
    await backend.conversations.add_message(ORG, message)

    def _fail(_: Method) -> Method:
        async def _raise(*args: Any, **kwargs: Any) -> Any:
            raise AutoReconnect("connection closed")

        return _raise

    with pytest.MonkeyPatch.context() as patch:
        _patch(patch, "delete_many", MESSAGES, _fail)
        with pytest.raises(AutoReconnect):
            await backend.conversations.delete_conversation(ORG, conversation.id)

    assert await backend.conversations.get_conversation(ORG, conversation.id) is None
    assert await backend.conversations.list_conversations(ORG, conversation.user_id) == []
    with pytest.raises(ConversationNotFoundError):
        await backend.conversations.add_message(
            ORG, Message(conversation.id, MessageRole.USER, "Too late")
        )

    await backend.conversations.delete_conversation(ORG, conversation.id)

    assert await backend.count_messages(conversation.id) == 0


async def test_a_message_written_after_its_conversation_was_deleted_is_removed(
    backend: MongoBackend, conversation: Conversation
) -> None:
    """The worst moment: the delete runs between the check and the insert."""

    def _delete_first(insert: Method) -> Method:
        async def _insert(*args: Any, **kwargs: Any) -> Any:
            await backend.conversations.delete_conversation(ORG, conversation.id)
            return await insert(*args, **kwargs)

        return _insert

    with pytest.MonkeyPatch.context() as patch:
        _patch(patch, "insert_one", MESSAGES, _delete_first)
        with pytest.raises(ConversationNotFoundError):
            await backend.conversations.add_message(
                ORG, Message(conversation.id, MessageRole.USER, "Hi")
            )

    assert await backend.count_messages(conversation.id) == 0


async def test_messages_of_the_same_millisecond_keep_their_order(
    backend: MongoBackend, conversation: Conversation
) -> None:
    """Also if the server's clock is behind the last message."""
    ahead = conversation.updated_at + timedelta(hours=1)
    conversations = await backend.connection.collection("conversations")
    await conversations.update_one({"_id": conversation.id}, {"$set": {"updated_at": ahead}})

    for number in range(20):
        await backend.conversations.add_message(
            ORG, Message(conversation.id, MessageRole.USER, str(number))
        )

    history = await backend.conversations.get_conversation(ORG, conversation.id)
    assert history is not None
    assert [message.content_markdown for message in history.messages] == [
        str(number) for number in range(20)
    ]
    times = [message.created_at for message in history.messages]
    assert times == sorted(set(times))
    assert times[0] > ahead


@pytest.mark.parametrize("number", [10**34, -(10**40)])
async def test_a_number_that_cannot_be_stored_exactly_is_refused(
    backend: MongoBackend, document_id: UUID, number: int
) -> None:
    await backend.rows.store_rows(document_id, ORG, None, [{"n": 1}])

    with pytest.raises(ValueError, match="34 digits"):
        await backend.rows.store_rows(document_id, ORG, None, [{"n": number}])

    assert await backend.rows.query_rows(document_id, ORG, None) == [{"n": 1}]
    assert await backend.count_rows(document_id) == 1


async def test_queries_use_an_index(backend: MongoBackend) -> None:
    conditions: dict[str, dict[str, Any]] = {
        "users": {"email": "a@example.com"},
        "documents": {"org_id": ORG},
        "conversations": {"org_id": ORG, "user_id": uuid4()},
        "messages": {"conversation_id": uuid4()},
        "tabular_column_profiles": {"document_id": uuid4(), "run": uuid4()},
        "tabular_rows": {"document_id": uuid4(), "run": uuid4()},
    }
    for name, condition in conditions.items():
        collection = await backend.connection.collection(name)
        plan = await collection.find(condition).explain()
        assert "IXSCAN" in str(plan["queryPlanner"]["winningPlan"]), name
