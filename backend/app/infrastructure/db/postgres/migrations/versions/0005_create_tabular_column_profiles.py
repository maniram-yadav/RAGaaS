"""create tabular_column_profiles table

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-30
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: str | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "tabular_column_profiles",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("document_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("table_name", sa.Text(), nullable=True),
        sa.Column("column_name", sa.Text(), nullable=False),
        sa.Column("dtype", sa.String(length=32), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("sample_values", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(
            ["document_id"],
            ["documents.id"],
            name="fk_tabular_column_profiles_document_id_documents",
            ondelete="CASCADE",
        ),
    )
    # Hashed, because an index entry is limited to about 2,700 bytes and a
    # column name, taken from the file, may be longer.
    op.create_index(
        "uq_tabular_column_profiles_document_id_table_name_column_name",
        "tabular_column_profiles",
        ["document_id", "table_name", sa.text("md5(column_name)")],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )


def downgrade() -> None:
    op.drop_index(
        "uq_tabular_column_profiles_document_id_table_name_column_name",
        table_name="tabular_column_profiles",
    )
    op.drop_table("tabular_column_profiles")
