"""Streamed answers over a real HTTP server, Postgres, Redis and Qdrant (STORY-024A).

`uvicorn` runs in the test's event loop, because httpx's in-process transport
neither delivers a body piece by piece nor disconnects. Set up as in
`test_chat_flow.py`; the embedding and LLM providers are offline fakes.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from socket import socket
from typing import Any
from uuid import uuid4

import pytest
import uvicorn
from httpx import AsyncClient, Response

from app.domain.generation import LLMProviderError
from app.infrastructure.auth.redis_token_blacklist import get_redis_client
from app.infrastructure.db.postgres.user_repository import PostgresUserRepository
from app.infrastructure.quota.redis_quota import RedisTokenUsage
from app.main import app
from tests.fakes import StreamingLLM
from tests.integration.chat.test_chat_flow import (  # noqa: F401 (fixture)
    FACT,
    QUESTION,
    _login,
    _upload,
    client,
)

URL = "/api/chat/message/stream"
TIMEOUT = 20


class _Server(uvicorn.Server):
    """Signals when it accepts connections."""

    def __init__(self, config: uvicorn.Config) -> None:
        super().__init__(config)
        self.ready = asyncio.Event()

    async def startup(self, sockets: list[socket] | None = None) -> None:
        await super().startup(sockets)
        self.ready.set()


@pytest.fixture
def llm() -> StreamingLLM:
    """Replaces the flow suite's LLM. It holds after its first piece."""
    llm = StreamingLLM("##Warranty\n", "It lasts ", "**27 months** [1].", tokens_used=321)
    llm.may_continue.clear()
    return llm


@pytest.fixture
async def server(client: AsyncClient) -> AsyncIterator[AsyncClient]:  # noqa: F811
    """A client of the app served over a real socket, with `client`'s wiring."""
    uvicorn_server = _Server(
        uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="off")
    )
    serving = asyncio.create_task(uvicorn_server.serve())
    try:
        await asyncio.wait_for(uvicorn_server.ready.wait(), TIMEOUT)
        port = uvicorn_server.servers[0].sockets[0].getsockname()[1]
        async with AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=TIMEOUT) as ac:
            yield ac
    finally:
        uvicorn_server.should_exit = True
        await serving


async def _events(response: Response) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """Yield each event as soon as it has arrived."""
    assert response.status_code == 200, await response.aread()
    name = ""
    async for line in response.aiter_lines():
        if line.startswith("event: "):
            name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            yield name, json.loads(line.removeprefix("data: "))


async def _messages(
    server: AsyncClient, headers: dict[str, str], conversation_id: str
) -> list[dict[str, Any]]:
    response = await server.get(f"/api/conversations/{conversation_id}", headers=headers)
    assert response.status_code == 200, response.text
    messages: list[dict[str, Any]] = response.json()["messages"]
    return messages


async def test_deltas_arrive_during_generation_and_done_is_the_stored_answer(
    server: AsyncClient, user_repository: PostgresUserRepository, llm: StreamingLLM
) -> None:
    headers = await _login(user_repository, f"org-{uuid4()}")
    document = await _upload(server, headers, FACT)

    async with server.stream("POST", URL, headers=headers, json={"message": QUESTION}) as response:
        events = _events(response)
        name, start = await anext(events)
        assert name == "conversation"
        conversation_id = start["conversation_id"]
        assert await anext(events) == ("delta", {"text": "##Warranty\n"})

        # The model is still generating; so far only the question is stored.
        assert not llm.completed
        stored = await _messages(server, headers, conversation_id)
        assert [(m["role"], m["content_markdown"]) for m in stored] == [("user", QUESTION)]

        llm.may_continue.set()
        *deltas, (last, done) = [event async for event in events]

    assert deltas == [("delta", {"text": "It lasts "}), ("delta", {"text": "**27 months** [1]."})]
    assert last == "done"
    assert done["conversation_id"] == conversation_id
    answer = done["message"]
    assert answer["content_markdown"] == (
        "## Warranty\nIt lasts **27 months** [1].\n\n## Sources\n\n- [1] `kettle.txt`"
    )
    [source] = answer["sources"]
    assert (source["document_id"], source["cited"]) == (document["id"], True)
    assert answer["tokens_used"] == 321
    _, stored_answer = await _messages(server, headers, conversation_id)
    assert stored_answer == answer
    assert FACT in llm.prompts[0]


async def test_a_failure_mid_stream_is_an_error_event_and_can_be_retried(
    server: AsyncClient, user_repository: PostgresUserRepository, llm: StreamingLLM
) -> None:
    headers = await _login(user_repository, None)
    complete = llm.pieces
    llm.pieces = ("Half an ", LLMProviderError("down"))
    llm.may_continue.set()

    async with server.stream("POST", URL, headers=headers, json={"message": QUESTION}) as response:
        events = [event async for event in _events(response)]

    assert [name for name, _ in events] == ["conversation", "delta", "error"]
    conversation_id = events[0][1]["conversation_id"]
    assert events[-1][1]["conversation_id"] == conversation_id
    assert [m["role"] for m in await _messages(server, headers, conversation_id)] == ["user"]

    llm.pieces = complete
    url = f"/api/chat/{conversation_id}/message/stream"
    async with server.stream("POST", url, headers=headers, json={"message": QUESTION}) as response:
        events = [event async for event in _events(response)]
    assert events[-1][0] == "done"
    roles = [m["role"] for m in await _messages(server, headers, conversation_id)]
    assert roles == ["user", "user", "assistant"]


async def test_a_disconnect_stops_the_llm_and_stores_no_answer(
    server: AsyncClient, user_repository: PostgresUserRepository, llm: StreamingLLM
) -> None:
    headers = await _login(user_repository, None)

    async with server.stream("POST", URL, headers=headers, json={"message": QUESTION}) as response:
        events = _events(response)
        _, start = await anext(events)
        assert (await anext(events))[0] == "delta"
        assert not llm.stopped.is_set()

    # The model never gets to continue: only the disconnect can stop it.
    await asyncio.wait_for(llm.stopped.wait(), TIMEOUT)
    assert not llm.completed
    messages = await _messages(server, headers, start["conversation_id"])
    assert [m["role"] for m in messages] == ["user"]


async def test_an_answer_cut_off_by_a_disconnect_still_counts_its_tokens(
    server: AsyncClient, user_repository: PostgresUserRepository, llm: StreamingLLM
) -> None:
    """STORY-056: otherwise the token quota could be avoided by hanging up in time."""
    org_id = f"org-{uuid4()}"
    headers = await _login(user_repository, org_id)
    month = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    usage = RedisTokenUsage(get_redis_client())
    await usage.start(org_id, month, 0)

    async with server.stream("POST", URL, headers=headers, json={"message": QUESTION}) as response:
        events = _events(response)
        while (await anext(events))[0] != "delta":
            pass
        before = await usage.get(org_id, month) or 0  # Only the classification so far.
    await asyncio.wait_for(llm.stopped.wait(), TIMEOUT)

    for _ in range(200):  # It is counted after the response has ended.
        after = await usage.get(org_id, month) or 0
        if after > before:
            break
        await asyncio.sleep(0.05)
    assert after > before
    assert not llm.completed


async def test_a_real_token_is_required(server: AsyncClient) -> None:
    for url in (URL, f"/api/chat/{uuid4()}/message/stream"):
        assert (await server.post(url, json={"message": "Q"})).status_code == 401
