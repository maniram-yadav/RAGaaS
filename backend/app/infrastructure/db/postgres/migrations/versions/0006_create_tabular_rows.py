"""create tabular_rows table

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0006"
down_revision: str | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tabular_rows",
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("table_name", sa.Text(), nullable=True),
        sa.Column("row_index", sa.Integer(), nullable=False),
        sa.Column("data", postgresql.JSONB(), nullable=False),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_tabular_rows_document_id_documents",
            ondelete="CASCADE",
        ),
    )
    op.create_index(
        "uq_tabular_rows_document_id_table_name_row_index",
        "tabular_rows",
        ["document_id", "table_name", "row_index"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    op.drop_index(
        "uq_tabular_rows_document_id_table_name_row_index", table_name="tabular_rows"
    )
    op.drop_table("tabular_rows")
