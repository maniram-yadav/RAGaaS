"""Upload a CSV -> ask -> Markdown table with narrative, over real infrastructure (STORY-033).

Set up as in `test_chat_flow.py`: Postgres, Redis, Qdrant, storage, auth and the
wiring of chat are real, and the bodies of the background tasks are awaited
directly. The LLM is scripted: it decides which columns and conditions a
question means, as a real one would, but computes nothing. Embeddings compare
words instead of meanings.
"""

from __future__ import annotations

import re
from datetime import date
from io import BytesIO
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from openpyxl import Workbook

from app.core.embedding_provider_factory import get_embedding_provider_factory
from app.core.repository_factory import get_repository_factory
from app.domain.chat import Message, MessageRole
from app.domain.ingestion.entities import Document
from app.infrastructure.db.postgres.user_repository import PostgresUserRepository
from app.main import app
from app.workers import ingestion_tasks, tabular_tasks
from tests.fakes import SpreadsheetChatLLM, WordEmbeddingProvider, parse_events
from tests.integration.chat.test_chat_flow import _login, client  # noqa: F401 (fixture)

CSV = """\
Order,Date,Region,Revenue,Remark
1,2024-02-28,North,1000.00,perfect
2,2024-03-01,North,0.10,delivery was late and the box damaged
3,2024-03-15,South,300.00,wrong colour
4,2024-03-31,North,0.20,friendly support
5,2024-04-02,North,7000.00,delivery was on time
"""
TOTAL_IN_MARCH = "What is the total revenue in the North region in March 2024?"
LATE = "Which remarks mention that the delivery was late?"


@pytest.fixture
def llm() -> SpreadsheetChatLLM:
    """Replaces the flow suite's LLM."""
    return SpreadsheetChatLLM()


@pytest.fixture
def chat(
    client: AsyncClient,  # noqa: F811
    llm: SpreadsheetChatLLM,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncClient:
    """The flow suite's client, with the follow-up tasks of a spreadsheet run in place."""
    embeddings = SimpleNamespace(get=AsyncMock(return_value=WordEmbeddingProvider()))
    app.dependency_overrides[get_embedding_provider_factory] = lambda: embeddings
    monkeypatch.setattr(ingestion_tasks, "get_embedding_provider_factory", lambda: embeddings)
    monkeypatch.setattr(
        tabular_tasks, "get_repository_factory", ingestion_tasks.get_repository_factory
    )
    monkeypatch.setattr(
        tabular_tasks,
        "get_llm_provider_factory",
        lambda: SimpleNamespace(get=AsyncMock(return_value=llm)),
    )

    async def _run_follow_ups(document: Document) -> None:
        await tabular_tasks._profile(document.id)
        await ingestion_tasks._index_table_rows(document.id, document.org_id)

    monkeypatch.setattr(ingestion_tasks, "_queue_tabular_follow_ups", _run_follow_ups)
    return client


async def _upload(
    chat: AsyncClient, headers: dict[str, str], filename: str, content: str | bytes
) -> dict[str, Any]:
    body = content.encode() if isinstance(content, str) else content
    response = await chat.post(
        "/api/documents/upload", headers=headers, files={"file": (filename, body)}
    )
    assert response.status_code == 201, response.text
    document_id = response.json()["id"]
    await ingestion_tasks._process(UUID(document_id))
    document = (await chat.get(f"/api/documents/{document_id}", headers=headers)).json()
    assert document["status"] == "ready"
    return dict(document)


async def _ask(chat: AsyncClient, headers: dict[str, str], question: str) -> dict[str, Any]:
    response = await chat.post("/api/chat/message", headers=headers, json={"message": question})
    assert response.status_code == 201, response.text
    return dict(response.json()["message"])


def _workbook() -> bytes:
    """The orders of `CSV` as one sheet of two."""
    workbook = Workbook()
    orders = workbook.active
    orders.title = "Orders 2024"
    header, *lines = (line.split(",") for line in CSV.splitlines())
    orders.append(header)
    for order, day, region, revenue, remark in lines:
        orders.append([int(order), date.fromisoformat(day), region, float(revenue), remark])
    workbook.create_sheet("Notes").append(["Topic"])
    workbook["Notes"].append(["none"])
    file = BytesIO()
    workbook.save(file)
    return file.getvalue()


async def _tables_everywhere(
    chat: AsyncClient, headers: dict[str, str], question: str
) -> list[dict[str, Any] | None]:
    """Ask with and without streaming, and return the `table` of every source.

    All three places that return a message must agree on it.
    """
    plain = (
        await chat.post("/api/chat/message", headers=headers, json={"message": question})
    ).json()
    url = f"/api/chat/{plain['conversation_id']}/message/stream"
    streamed = await chat.post(url, headers=headers, json={"message": question})
    name, done = parse_events(streamed.text)[-1]
    assert name == "done"
    history = await chat.get(f"/api/conversations/{plain['conversation_id']}", headers=headers)
    _, first, _, second = history.json()["messages"]
    assert (first, second) == (plain["message"], done["message"])

    tables = [source["table"] for source in first["sources"]]
    assert tables == [source["table"] for source in second["sources"]]
    return tables


def _expect_sum_in_march(llm: SpreadsheetChatLLM, table: str = "orders") -> None:
    llm.selection = {
        "table": table,
        "columns": ["Date", "Region", "Revenue"],
        "mode": "analytical",
        "aggregation": ("sum", "Revenue"),
    }
    llm.conditions.append(
        {
            "conditions": [
                ("in the North region", "Region", "eq", "North"),
                ("in March 2024", "Date", "eq", "2024-03"),
            ]
        }
    )


async def test_an_analytical_question_gets_the_computed_value_as_table_and_narrative(
    chat: AsyncClient, user_repository: PostgresUserRepository, llm: SpreadsheetChatLLM
) -> None:
    """The story's acceptance criterion, row lookup mode."""
    headers = await _login(user_repository, f"org-{uuid4()}")
    document = await _upload(chat, headers, "orders.csv", CSV)
    _expect_sum_in_march(llm)

    def write(prompt: str) -> str:
        # Only the prompt can tell the model the value.
        value = re.search(r"The sum of Revenue is ([\d.]+)\.", prompt)
        assert value is not None
        return f"In March 2024, the North region made **{value[1]}** in revenue."

    llm.write = write

    answer = await _ask(chat, headers, TOTAL_IN_MARCH)

    # 0.10 + 0.20, without the other region and months.
    assert answer["content_markdown"] == (
        "In March 2024, the North region made **0.3** in revenue.\n\n"
        "Computed from `orders.csv` [1]:\n\n"
        "| Sum of Revenue | Matching rows |\n| --- | --- |\n| 0.3 | 2 |\n\n"
        '- Conditions applied: Region = "North"; Date ≥ "2024-03-01"; Date \\< "2024-04-01".\n\n'
        "## Sources\n\n- [1] `orders.csv`"
    )
    (source,) = answer["sources"]
    assert (source["document_id"], source["source"]) == (document["id"], "orders.csv")
    assert (source["number"], source["cited"], source["page"]) == (1, True, None)
    assert answer["tokens_used"] == 77


async def test_a_number_the_model_made_up_is_not_shown(
    chat: AsyncClient, user_repository: PostgresUserRepository, llm: SpreadsheetChatLLM
) -> None:
    headers = await _login(user_repository, f"org-{uuid4()}")
    await _upload(chat, headers, "orders.csv", CSV)
    _expect_sum_in_march(llm)
    llm.write = lambda prompt: "The North made 1000.3 in total."

    markdown = (await _ask(chat, headers, TOTAL_IN_MARCH))["content_markdown"]

    assert "1000.3" not in markdown
    assert markdown.startswith("The sum of Revenue is 0.3.")


async def test_a_descriptive_question_gets_the_closest_rows_as_table_and_narrative(
    chat: AsyncClient, user_repository: PostgresUserRepository, llm: SpreadsheetChatLLM
) -> None:
    """The story's acceptance criterion, row search mode."""
    headers = await _login(user_repository, f"org-{uuid4()}")
    document = await _upload(chat, headers, "orders.csv", CSV)
    llm.selection = {
        "table": "orders",
        "columns": ["Remark"],
        "mode": "descriptive",
        "aggregation": None,
    }

    def write(prompt: str) -> str:
        # The best match comes first.
        rows = re.findall(r'^\{"Order": "(\d+)".*"Remark": "(.+)"\}$', prompt, re.MULTILINE)
        return f"Order {rows[0][0]} says: {rows[0][1]}."

    llm.write = write

    answer = await _ask(chat, headers, LATE)

    markdown = answer["content_markdown"]
    assert markdown.startswith(
        "Order 2 says: delivery was late and the box damaged.\n\n"
        "Found in `orders.csv` [1]:\n\n"
        "| Order | Date | Region | Revenue | Remark |\n"
        "| --- | --- | --- | --- | --- |\n"
        "| 2 | 2024-03-01 | North | 0.1 | delivery was late and the box damaged |\n"
        "| 5 | "
    )
    assert "best match first. Some may not fit the question, and there may be others" in markdown
    assert markdown.endswith("## Sources\n\n- [1] `orders.csv`")
    assert [source["document_id"] for source in answer["sources"]] == [document["id"]]


async def test_an_unsupported_question_gets_the_reason_and_no_value(
    chat: AsyncClient, user_repository: PostgresUserRepository, llm: SpreadsheetChatLLM
) -> None:
    headers = await _login(user_repository, f"org-{uuid4()}")
    await _upload(chat, headers, "orders.csv", CSV)
    llm.selection = {
        "table": "orders",
        "columns": ["Revenue"],
        "mode": "analytical",
        "aggregation": None,
    }
    llm.conditions.append({"unsupported": ["highest"]})
    llm.write = lambda prompt: "The highest revenue is 7000."

    answer = await _ask(chat, headers, "What is the highest revenue?")

    assert answer["content_markdown"] == (
        "No answer was computed from `orders.csv`:\n\n- “highest”: Not possible."
    )
    assert answer["sources"] == []
    assert llm.answer_prompts == []


async def test_questions_about_documents_are_still_answered_from_them(
    chat: AsyncClient, user_repository: PostgresUserRepository, llm: SpreadsheetChatLLM
) -> None:
    headers = await _login(user_repository, f"org-{uuid4()}")
    fact = "The warranty of the Zephyr kettle lasts 27 months."
    kettle = await _upload(chat, headers, "kettle.txt", fact)
    await _upload(chat, headers, "orders.csv", CSV)
    llm.write = lambda prompt: "It lasts 27 months [1]." if fact in prompt else "Unknown."

    answer = await _ask(chat, headers, "How long is the warranty of the kettle?")

    assert answer["content_markdown"] == (
        "It lasts 27 months [1].\n\n## Sources\n\n- [1] `kettle.txt`"
    )
    assert [source["document_id"] for source in answer["sources"]] == [kettle["id"]]
    assert "delivery" not in llm.answer_prompts[-1]


async def test_another_orgs_and_deleted_spreadsheets_are_not_used(
    chat: AsyncClient, user_repository: PostgresUserRepository, llm: SpreadsheetChatLLM
) -> None:
    owner = await _login(user_repository, f"org-{uuid4()}")
    outsider = await _login(user_repository, f"org-{uuid4()}")
    document = await _upload(chat, owner, "orders.csv", CSV)
    # Choosing a table that isn't in the prompt fails, so it must not even be asked.
    _expect_sum_in_march(llm)

    assert (await _ask(chat, outsider, TOTAL_IN_MARCH))["sources"] == []

    deleted = await chat.delete(f"/api/documents/{document['id']}", headers=owner)
    assert deleted.status_code == 204
    assert (await _ask(chat, owner, TOTAL_IN_MARCH))["sources"] == []
    for prompt in llm.answer_prompts:
        assert "(no matching sources were found)" in prompt


async def test_the_streaming_endpoint_gives_the_same_answer_once_it_is_checked(
    chat: AsyncClient, user_repository: PostgresUserRepository, llm: SpreadsheetChatLLM
) -> None:
    headers = await _login(user_repository, f"org-{uuid4()}")
    await _upload(chat, headers, "orders.csv", CSV)
    llm.write = lambda prompt: "It was 0.3."
    _expect_sum_in_march(llm)
    plain = await _ask(chat, headers, TOTAL_IN_MARCH)
    _expect_sum_in_march(llm)

    response = await chat.post(
        "/api/chat/message/stream", headers=headers, json={"message": TOTAL_IN_MARCH}
    )

    events = parse_events(response.text)
    assert [name for name, _ in events] == ["conversation", "done"]
    assert events[-1][1]["message"]["content_markdown"] == plain["content_markdown"]
    assert plain["content_markdown"].startswith("It was 0.3.")


@pytest.mark.parametrize(
    ("filename", "label", "sheet"),
    [("orders.csv", "orders", None), ("orders.xlsx", "orders: Orders 2024", "Orders 2024")],
)
async def test_sources_name_the_sheet_and_columns_of_the_answer(
    chat: AsyncClient,
    user_repository: PostgresUserRepository,
    llm: SpreadsheetChatLLM,
    filename: str,
    label: str,
    sheet: str | None,
) -> None:
    """STORY-033A, for both answer modes and all three ways to get a message."""
    headers = await _login(user_repository, f"org-{uuid4()}")
    await _upload(chat, headers, filename, CSV if sheet is None else _workbook())

    # Row lookup, a value: neither of the filtered columns. Asked twice.
    _expect_sum_in_march(llm, label)
    _expect_sum_in_march(llm, label)
    assert await _tables_everywhere(chat, headers, TOTAL_IN_MARCH) == [
        {"sheet": sheet, "columns": ["Revenue"]}
    ]

    # Row lookup, a list of rows.
    llm.selection = {
        "table": label,
        "columns": ["Order", "Region", "Remark"],
        "mode": "analytical",
        "aggregation": None,
    }
    in_south = {"conditions": [("in the South region", "Region", "eq", "South")]}
    llm.conditions += [in_south, in_south]
    question = "List the order and remark in the South region"
    assert await _tables_everywhere(chat, headers, question) == [
        {"sheet": sheet, "columns": ["Order", "Remark"]}
    ]

    # Row search: whole rows are shown, but only one column was selected.
    llm.selection = {
        "table": label,
        "columns": ["Remark"],
        "mode": "descriptive",
        "aggregation": None,
    }
    assert await _tables_everywhere(chat, headers, LATE) == [
        {"sheet": sheet, "columns": ["Remark"]}
    ]


async def test_sources_that_are_no_spreadsheet_or_stored_earlier_have_no_table(
    chat: AsyncClient,
    user_repository: PostgresUserRepository,
    llm: SpreadsheetChatLLM,
) -> None:
    """STORY-033A."""
    org_id = f"org-{uuid4()}"
    headers = await _login(user_repository, org_id)
    fact = "The warranty of the Zephyr kettle lasts 27 months."
    await _upload(chat, headers, "kettle.txt", fact)
    llm.write = lambda prompt: "It lasts 27 months [1]."
    question = "How long is the warranty of the kettle?"
    assert await _tables_everywhere(chat, headers, question) == [None]

    body = (
        await chat.post("/api/chat/message", headers=headers, json={"message": question})
    ).json()
    old_source = {key: v for key, v in body["message"]["sources"][0].items() if key != "table"}
    repositories = app.dependency_overrides[get_repository_factory]()
    await (await repositories.get_conversation_repository()).add_message(
        org_id,
        Message(
            UUID(body["conversation_id"]), MessageRole.ASSISTANT, "Old", sources_json=[old_source]
        ),
    )

    history = await chat.get(f"/api/conversations/{body['conversation_id']}", headers=headers)

    assert history.status_code == 200, history.text
    assert history.json()["messages"][-1]["sources"] == [{**old_source, "table": None}]
