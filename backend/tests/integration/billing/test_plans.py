"""STORY-052: `GET /api/plans` over a real Postgres and MongoDB, seeded by the command.

Requests go through the process-wide `ConfigService` and factories, as in production.
"""

from __future__ import annotations

import os
import subprocess
import sys

from httpx import AsyncClient

from app.core.config import get_config_service
from tests.integration.db.postgres.conftest import BACKEND_ROOT

SEEDED = [
    {
        "id": "5d0c7b52-6f0e-4c55-9d0a-3f1b6f6a0001",
        "name": "Free",
        "price_cents": 0,
        "currency": "USD",
        "interval": "month",
        "quotas_json": {"max_docs": 10, "max_tokens_per_month": 100_000, "max_seats": 1},
    },
    {
        "id": "5d0c7b52-6f0e-4c55-9d0a-3f1b6f6a0002",
        "name": "Pro",
        "price_cents": 2_900,
        "currency": "USD",
        "interval": "month",
        "quotas_json": {"max_docs": 500, "max_tokens_per_month": 2_000_000, "max_seats": 5},
    },
    {
        "id": "5d0c7b52-6f0e-4c55-9d0a-3f1b6f6a0003",
        "name": "Enterprise",
        "price_cents": 29_900,
        "currency": "USD",
        "interval": "month",
        "quotas_json": {"max_docs": 10_000, "max_tokens_per_month": 50_000_000, "max_seats": 100},
    },
]


def _seed(*arguments: str) -> str:
    """Run the command as an operator does, in its own process."""
    result = subprocess.run(
        [sys.executable, "-m", "app.maintenance.seed_plans", *arguments],
        cwd=BACKEND_ROOT,
        env=dict(os.environ),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert result.returncode == 0, result.stderr
    return result.stdout


async def _plans(client: AsyncClient) -> object:
    response = await client.get("/api/plans")  # No Authorization header.
    assert response.status_code == 200, response.text
    return response.json()


async def test_seeded_plans_are_public_on_both_databases(client: AsyncClient) -> None:
    config = get_config_service()
    assert await _plans(client) == []

    assert _seed().count("added") == 3  # The active one: Postgres.
    assert await _plans(client) == SEEDED

    # Before the switch, so that there is no moment without plans.
    assert _seed("--backend", "mongo").count("added") == 3
    await config.set("db", {"active": "mongo"})
    assert await _plans(client) == SEEDED

    assert _seed().count("already there") == 3  # Now the active one is MongoDB.
    assert await _plans(client) == SEEDED

    await config.set("db", {"active": "postgres"})
    assert await _plans(client) == SEEDED
