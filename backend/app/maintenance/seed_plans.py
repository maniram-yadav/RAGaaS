"""Stores the default plans in a database that doesn't have them yet.

Run from `backend/`, after the migrations, and for another database before
switching `db.active` to it:

    python -m app.maintenance.seed_plans                   # the active database
    python -m app.maintenance.seed_plans --backend mongo   # this one

Running it again is safe: a plan that is already stored is never changed.
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Sequence

from app.core.repository_factory import available_backends, get_repository_factory
from app.domain.billing.default_plans import DEFAULT_PLANS
from app.domain.billing.repository import IPlanRepository


async def seed(repository: IPlanRepository) -> int:
    """Store the default plans that are missing, and return how many those were."""
    added = 0
    for plan in DEFAULT_PLANS:
        stored = await repository.add_if_missing(plan)
        added += stored
        print(f"{plan.name}: {'added' if stored else 'already there, not changed'}")
    return added


async def _run(backend: str | None) -> None:
    await seed(await get_repository_factory().get_plan_repository(backend))


def main(argv: Sequence[str] | None = None) -> None:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description="Store the default plans that are missing.")
    parser.add_argument(
        "--backend",
        choices=sorted(available_backends()),
        help="database to store them in (default: the active one)",
    )
    asyncio.run(_run(parser.parse_args(argv).backend))


if __name__ == "__main__":
    main()
