"""Migration `0004` against a real Postgres: it matches the ORM models and can
be reverted. Kept apart from the repository tests because it drops the tables.
"""

from __future__ import annotations

import asyncio

from alembic import command
from alembic.autogenerate import compare_metadata
from alembic.config import Config
from alembic.migration import MigrationContext
from sqlalchemy import Connection, inspect
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.infrastructure.db.postgres.base import Base
from app.infrastructure.db.postgres.session import create_postgres_engine
from tests.integration.db.postgres.conftest import ALEMBIC_INI, MIGRATIONS_DIR

TABLES = {"conversations", "messages"}


async def test_migration_matches_the_models(
    postgres_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    def differences(connection: Connection) -> list[object]:
        context = MigrationContext.configure(
            connection,
            opts={
                "compare_type": True,
                "include_name": lambda name, kind, _: kind != "table" or name in TABLES,
                "include_object": lambda obj, name, kind, *_: kind != "table" or name in TABLES,
            },
        )
        return list(compare_metadata(context, Base.metadata))

    async with postgres_sessionmaker() as session:
        connection = await session.connection()
        tables = await connection.run_sync(lambda sync: inspect(sync).get_table_names())
        assert set(tables) >= TABLES
        assert await connection.run_sync(differences) == []


def test_migration_can_be_reverted_and_reapplied(_postgres_env: None) -> None:
    async def tables() -> set[str]:
        engine = create_postgres_engine()
        try:
            async with engine.connect() as connection:
                return set(
                    await connection.run_sync(lambda sync: inspect(sync).get_table_names())
                )
        finally:
            await engine.dispose()

    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS_DIR))

    command.downgrade(config, "0003")
    assert not TABLES & asyncio.run(tables())

    command.upgrade(config, "head")
    assert TABLES <= asyncio.run(tables())
