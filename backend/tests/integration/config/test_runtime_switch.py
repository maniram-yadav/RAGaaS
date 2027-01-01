"""STORY-049: changing `system_config` moves a running backend to the other strategy."""

from __future__ import annotations

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from httpx import AsyncClient
from motor.motor_asyncio import AsyncIOMotorClient

from app.api.chat import get_pii_masking_handler
from app.api.documents import get_document_processing_enqueuer
from app.core.config import ConfigService, get_config_service
from app.core.moderation_provider_factory import get_moderation_provider_factory
from app.core.settings import get_settings
from app.main import app
from app.workers.celery_app import build_celery_app
from tests.contract.llm_backends import FakeAnthropic, FakeLLMApi, FakeOpenAI
from tests.fakes import EmailMaskingHandler, FakeModerationProvider
from tests.integration.storage.conftest import BUCKET, REGION
from tests.unit.core.test_config import FakeClock

BACKEND_ROOT = Path(__file__).resolve().parents[3]
S3 = {"active": "s3", "s3": {"bucket": BUCKET, "region": REGION}}
TTL = 30


async def _signup(client: AsyncClient, email: str) -> dict[str, str]:
    """Create an account and return its `Authorization` header."""
    account = {"email": email, "password": "s3cret!!!", "name": "Switch"}
    response = await client.post("/api/auth/signup", json=account)
    assert response.status_code == 201, response.text
    return await _login(client, email)


async def _login(client: AsyncClient, email: str) -> dict[str, str]:
    response = await client.post(
        "/api/auth/login", data={"username": email, "password": "s3cret!!!"}
    )
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


async def _upload(client: AsyncClient, headers: dict[str, str], name: str) -> str:
    response = await client.post(
        "/api/documents/upload", files={"file": (name, b"n\n1\n")}, headers=headers
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def _on_disk(directory: Path) -> set[str]:
    return {path.name.partition("_")[2] for path in directory.glob("*")}


def _on_s3(s3_admin: Any) -> set[str]:
    found = s3_admin.list_objects_v2(Bucket=BUCKET).get("Contents", [])
    return {item["Key"].partition("_")[2] for item in found}


async def test_uploads_go_to_the_new_storage_once_the_ttl_has_expired(
    client: AsyncClient,
    clock: FakeClock,
    other_process: ConfigService,
    s3_admin: Any,
    local_directory: Path,
) -> None:
    """The story's scenario: `storage.active` goes from `local` to `s3`, and back."""
    headers = await _signup(client, f"{uuid4()}@example.com")
    await _upload(client, headers, "before.csv")

    await other_process.set("storage", S3)
    clock.advance(TTL)
    await _upload(client, headers, "cached.csv")
    assert _on_disk(local_directory) == {"before.csv", "cached.csv"}
    assert _on_s3(s3_admin) == set()

    clock.advance(1)
    await _upload(client, headers, "after.csv")
    assert _on_disk(local_directory) == {"before.csv", "cached.csv"}
    assert _on_s3(s3_admin) == {"after.csv"}

    await other_process.set("storage", {"active": "local"})
    clock.advance(TTL + 1)
    await _upload(client, headers, "back.csv")
    assert _on_disk(local_directory) == {"before.csv", "cached.csv", "back.csv"}


async def test_requests_use_the_new_database_once_the_ttl_has_expired(
    client: AsyncClient,
    clock: FakeClock,
    other_process: ConfigService,
    mongo_client: AsyncIOMotorClient[dict[str, Any]],
) -> None:
    email = f"{uuid4()}@example.com"
    in_mongo = mongo_client[get_settings().mongo_db]["users"]
    in_postgres = await _signup(client, email)

    await other_process.set("db", {"active": "mongo"})
    clock.advance(TTL)
    assert (await client.get("/api/documents", headers=in_postgres)).status_code == 200

    clock.advance(1)
    assert (await client.get("/api/documents", headers=in_postgres)).status_code == 401
    assert await in_mongo.count_documents({"email": email}) == 0
    await _signup(client, email)
    assert await in_mongo.count_documents({"email": email}) == 1

    await other_process.set("db", {"active": "postgres"})
    clock.advance(TTL + 1)
    assert (await client.get("/api/documents", headers=in_postgres)).status_code == 200


@pytest.fixture
async def vendors(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[dict[str, FakeLLMApi]]:
    """Chat with fake vendor APIs behind the real providers, told apart by host name."""
    apis: dict[str, FakeLLMApi] = {
        "api.openai.com": FakeOpenAI(),
        "api.anthropic.com": FakeAnthropic(),
    }

    async def route(_transport: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        return apis[request.url.host](request)

    for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_URL", "OPENAI_API_BASE", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", route)
    moderation = SimpleNamespace(get=AsyncMock(return_value=FakeModerationProvider()))
    app.dependency_overrides[get_moderation_provider_factory] = lambda: moderation
    app.dependency_overrides[get_pii_masking_handler] = EmailMaskingHandler
    yield apis


async def test_chat_uses_the_new_llm_provider_once_the_ttl_has_expired(
    client: AsyncClient,
    clock: FakeClock,
    other_process: ConfigService,
    vendors: dict[str, FakeLLMApi],
) -> None:
    openai, anthropic = vendors["api.openai.com"], vendors["api.anthropic.com"]
    openai.pieces, anthropic.pieces = ["From OpenAI"], ["From Anthropic"]
    headers = await _signup(client, f"{uuid4()}@example.com")

    async def ask() -> str:
        response = await client.post("/api/chat/message", json={"message": "hi"}, headers=headers)
        assert response.status_code == 201, response.text
        return str(response.json()["message"]["content_markdown"])

    assert await ask() == "From OpenAI"

    await other_process.set("llm", {"active": "anthropic", "model": "claude-haiku-4-5"})
    clock.advance(TTL)
    assert await ask() == "From OpenAI"

    clock.advance(1)
    assert await ask() == "From Anthropic"
    assert {sent.model for sent in anthropic.requests} == {"claude-haiku-4-5"}
    assert {sent.model for sent in openai.requests} == {"gpt-4o-mini"}


async def test_a_change_made_by_the_api_process_applies_to_its_next_request(
    client: AsyncClient, clock: FakeClock, s3_admin: Any, local_directory: Path
) -> None:
    headers = await _signup(client, f"{uuid4()}@example.com")
    await _upload(client, headers, "before.csv")

    await get_config_service().set("storage", S3)
    await _upload(client, headers, "after.csv")

    assert _on_disk(local_directory) == {"before.csv"}
    assert _on_s3(s3_admin) == {"after.csv"}


@pytest.fixture
def worker(client: AsyncClient, tmp_path: Path) -> Iterator[Path]:
    """A real Celery worker in a process of its own, fed by uploads. Yields its log.

    Its config cache never expires by itself during the test. Without an API key, it
    can't call OpenAI after processing a spreadsheet.
    """
    celery = build_celery_app()
    app.dependency_overrides[get_document_processing_enqueuer] = lambda: (
        lambda document_id: celery.send_task("ingestion.process_document", args=[document_id])
    )
    environment = {
        **os.environ,
        "PYTHONPATH": str(BACKEND_ROOT),
        "OPENAI_API_KEY": "",
        "CONFIG_CACHE_TTL_SECONDS": "3600",
    }
    log = tmp_path / "worker.log"
    command = [sys.executable, "-m", "celery", "-A", "app.workers.celery_app", "worker"]
    with log.open("wb") as output:
        running = subprocess.Popen(
            [*command, "--loglevel=INFO"],
            cwd=tmp_path,
            env=environment,
            stdout=output,
            stderr=subprocess.STDOUT,
        )
        try:
            yield log
        finally:
            running.terminate()
            try:
                running.wait(20)
            except subprocess.TimeoutExpired:
                running.kill()
                running.wait()


async def test_a_worker_processes_what_was_uploaded_right_after_a_change(
    client: AsyncClient, worker: Path, s3_admin: Any
) -> None:
    """The API has already switched, but a worker relying on its cache would still look
    for the file, or the document, in the old place until the TTL has expired."""

    async def process(headers: dict[str, str], name: str) -> None:
        document_id = await _upload(client, headers, name)
        status = "uploaded"
        try:
            async with asyncio.timeout(60):
                while status in ("uploaded", "processing"):
                    await asyncio.sleep(0.1)
                    url = f"/api/documents/{document_id}"
                    status = (await client.get(url, headers=headers)).json()["status"]
        except TimeoutError:
            pass
        assert status == "ready", f"{name} is {status}:\n{worker.read_text(errors='replace')}"

    headers = await _signup(client, f"{uuid4()}@example.com")
    await process(headers, "local.csv")

    await get_config_service().set("storage", S3)
    await process(headers, "s3.csv")
    assert _on_s3(s3_admin) == {"s3.csv"}

    await get_config_service().set("db", {"active": "mongo"})
    headers = await _signup(client, f"{uuid4()}@example.com")
    await process(headers, "mongo.csv")
