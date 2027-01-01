"""Migration `0007` against a real Postgres: it matches the ORM model and can
be reverted. Kept apart from the repository tests because it drops the table.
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

TABLE = "admin_audit_logs"


async def test_migration_matches_the_model(
    postgres_sessionmaker: async_sessionmaker[AsyncSession],
) -> None:
    def differences(connection: Connection) -> list[object]:
        context = MigrationContext.configure(
            connection,
            opts={
                "compare_type": True,
                "include_name": lambda name, kind, _: kind != "table" or name == TABLE,
                "include_object": lambda obj, name, kind, *_: kind != "table" or name == TABLE,
            },
        )
        return list(compare_metadata(context, Base.metadata))

    async with postgres_sessionmaker() as session:
        connection = await session.connection()
        assert await connection.run_sync(lambda sync: inspect(sync).has_table(TABLE))
        assert await connection.run_sync(differences) == []


def test_migration_can_be_reverted_and_reapplied(_postgres_env: None) -> None:
    async def has_table() -> bool:
        engine = create_postgres_engine()
        try:
            async with engine.connect() as connection:
                return await connection.run_sync(lambda sync: inspect(sync).has_table(TABLE))
        finally:
            await engine.dispose()

    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(MIGRATIONS_DIR))

    command.downgrade(config, "0006")
    assert not asyncio.run(has_table())

    command.upgrade(config, "head")
    assert asyncio.run(has_table())
