"""Add embedding_chunks (pgvector) - resume chunk embeddings for semantic retrieval

Revision ID: 202610010001
Revises: 202609200001
Create Date: 2026-10-01 00:00:00.000000

Additive only: on PostgreSQL enables the `vector` extension and creates one
new table with an HNSW cosine index. No existing table or column is touched
(`resumes.resume_vector` stays the TF-IDF column).

PostgreSQL-specific parts (extension, `vector` column, HNSW index) are only
emitted on PostgreSQL; on any other dialect the vector column falls back to
TEXT so the schema can still be created for tests.

Downgrade drops only this table (and its indexes). It deliberately does NOT
drop the `vector` extension: other objects may depend on it and an extension
is database-wide state that this migration cannot prove it alone created.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "202610010001"
down_revision: Union[str, None] = "202609200001"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

EMBEDDING_DIMENSIONS = 1536


def _is_postgresql() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def upgrade() -> None:
    postgres = _is_postgresql()
    if postgres:
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")

    op.create_table(
        "embedding_chunks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("resume_id", sa.Uuid(), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("section", sa.String(length=32), nullable=False),
        sa.Column("chunk_text", sa.Text(), nullable=False),
        sa.Column(
            "embedding",
            Vector(EMBEDDING_DIMENSIONS) if postgres else sa.Text(),
            nullable=False,
        ),
        sa.Column("embedding_model", sa.String(length=100), nullable=False),
        sa.Column("embedding_dimension", sa.Integer(), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("source_hash", sa.String(length=64), nullable=False),
        sa.Column("chunking_version", sa.String(length=64), nullable=False),
        sa.Column(
            "metadata",
            sa.JSON().with_variant(postgresql.JSONB(), "postgresql"),
            nullable=False,
        ),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.ForeignKeyConstraint(
            ["resume_id"],
            ["resumes.id"],
            name=op.f("fk_embedding_chunks_resume_id_resumes"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_embedding_chunks")),
        sa.UniqueConstraint("resume_id", "chunk_index", name="uq_embedding_chunks_resume_index"),
        sa.UniqueConstraint("resume_id", "content_hash", name="uq_embedding_chunks_resume_hash"),
    )
    op.create_index(op.f("ix_embedding_chunks_resume_id"), "embedding_chunks", ["resume_id"])
    op.create_index(
        "ix_embedding_chunks_cache",
        "embedding_chunks",
        ["content_hash", "embedding_model", "embedding_dimension"],
    )
    op.create_index(
        "ix_embedding_chunks_resume_section", "embedding_chunks", ["resume_id", "section"]
    )
    if postgres:
        # Approximate nearest-neighbour index for cosine distance (`<=>`).
        op.execute(
            "CREATE INDEX ix_embedding_chunks_embedding_hnsw ON embedding_chunks "
            "USING hnsw (embedding vector_cosine_ops)"
        )


def downgrade() -> None:
    if _is_postgresql():
        op.execute("DROP INDEX IF EXISTS ix_embedding_chunks_embedding_hnsw")
    op.drop_index("ix_embedding_chunks_resume_section", table_name="embedding_chunks")
    op.drop_index("ix_embedding_chunks_cache", table_name="embedding_chunks")
    op.drop_index(op.f("ix_embedding_chunks_resume_id"), table_name="embedding_chunks")
    op.drop_table("embedding_chunks")
