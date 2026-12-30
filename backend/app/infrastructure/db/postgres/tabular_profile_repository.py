"""`PostgresTabularProfileRepository` — the first `ITabularProfileRepository`.

Self-registers under `"postgres"` in `app.core.repository_factory`.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.repository_factory import register_tabular_profile_repository
from app.domain.ingestion.entities import DocumentStatus
from app.domain.ingestion.errors import DocumentNotFoundError
from app.domain.processing.column_profile import ITabularProfileRepository, TabularColumnProfile
from app.infrastructure.db.postgres.models import DocumentModel, TabularColumnProfileModel
from app.infrastructure.db.postgres.session import get_postgres_sessionmaker


def _to_entity(row: TabularColumnProfileModel) -> TabularColumnProfile:
    return TabularColumnProfile(
        id=row.id,
        document_id=row.document_id,
        table_name=row.table_name,
        column_name=row.column_name,
        dtype=row.dtype,
        description=row.description,
        sample_values=row.sample_values,
    )


class PostgresTabularProfileRepository(ITabularProfileRepository):
    """SQLAlchemy 2.0 async implementation of `ITabularProfileRepository` (Postgres)."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def bulk_create(
        self, document_id: UUID, org_id: str, profiles: Sequence[TabularColumnProfile]
    ) -> None:
        if any(profile.document_id != document_id for profile in profiles):
            raise ValueError(f"Every profile must belong to document {document_id!s}")
        async with self._sessionmaker() as session:
            # Locks the document, so that it can't be deleted meanwhile and two
            # runs of a retried task replace the profiles one after the other.
            found = await session.scalar(
                select(DocumentModel.id)
                .where(
                    DocumentModel.id == document_id,
                    DocumentModel.org_id == org_id,
                    DocumentModel.status != DocumentStatus.DELETING.value,
                )
                .with_for_update()
            )
            if found is None:
                raise DocumentNotFoundError(document_id)
            await session.execute(
                delete(TabularColumnProfileModel).where(
                    TabularColumnProfileModel.document_id == document_id
                )
            )
            if profiles:
                await session.execute(
                    insert(TabularColumnProfileModel),
                    [
                        {
                            "id": profile.id,
                            "document_id": document_id,
                            "position": position,
                            "table_name": profile.table_name,
                            "column_name": profile.column_name,
                            "dtype": profile.dtype,
                            "description": profile.description,
                            "sample_values": profile.sample_values,
                        }
                        for position, profile in enumerate(profiles)
                    ],
                )
            await session.commit()

    async def get_by_document(
        self, document_id: UUID, org_id: str
    ) -> list[TabularColumnProfile]:
        async with self._sessionmaker() as session:
            rows = await session.scalars(
                select(TabularColumnProfileModel)
                .join(DocumentModel, DocumentModel.id == TabularColumnProfileModel.document_id)
                .where(DocumentModel.id == document_id, DocumentModel.org_id == org_id)
                .order_by(TabularColumnProfileModel.position)
            )
            return [_to_entity(row) for row in rows]


@register_tabular_profile_repository("postgres")
def _build_postgres_tabular_profile_repository() -> ITabularProfileRepository:
    """Registry builder used by `RepositoryFactory.get_tabular_profile_repository()`."""
    return PostgresTabularProfileRepository(get_postgres_sessionmaker())
