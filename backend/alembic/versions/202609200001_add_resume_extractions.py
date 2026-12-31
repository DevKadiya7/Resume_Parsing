"""Add resume_extractions — versioned LLM/regex structured extraction results

Revision ID: 202609200001
Revises: 202609100001
Create Date: 2026-09-20 00:00:00.000000

Additive only: creates one new table. No existing table or column is
touched, and downgrade drops just that table.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "202609200001"
down_revision: Union[str, None] = "202609100001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "resume_extractions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("resume_id", sa.Uuid(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("extraction_method", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("fallback_reason", sa.String(length=32), nullable=True),
        sa.Column("model_name", sa.String(length=100), nullable=True),
        sa.Column("pipeline_version", sa.String(length=50), nullable=False),
        sa.Column("schema_version", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("source_chars", sa.Integer(), nullable=False),
        sa.Column("truncated", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("ungrounded_dropped", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "extracted_data",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "extraction_timestamp",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["resume_id"], ["resumes.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("resume_id", "version", name="uq_resume_extractions_resume_version"),
    )
    op.create_index(
        op.f("ix_resume_extractions_resume_id"), "resume_extractions", ["resume_id"]
    )
    op.create_index(
        op.f("ix_resume_extractions_extraction_timestamp"),
        "resume_extractions",
        ["extraction_timestamp"],
    )
    op.create_index(
        "ix_resume_extractions_resume_hash", "resume_extractions", ["resume_id", "content_hash"]
    )


def downgrade() -> None:
    op.drop_index("ix_resume_extractions_resume_hash", table_name="resume_extractions")
    op.drop_index(
        op.f("ix_resume_extractions_extraction_timestamp"), table_name="resume_extractions"
    )
    op.drop_index(op.f("ix_resume_extractions_resume_id"), table_name="resume_extractions")
    op.drop_table("resume_extractions")
