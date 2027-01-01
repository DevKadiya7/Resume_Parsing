"""ORM model for resume text chunks and their embedding vectors.

One row per chunk of one resume. The vector lives in this table's own
`embedding` column: it is unrelated to `resumes.resume_vector` (the TF-IDF
bytes used by classification/matching), and the two never share storage or
semantics.

Rows for a resume are replaced as a set, in one transaction, when its text,
the embedding model/dimension or the chunking version changes - so a
resume's chunks always come from a single (source, model, version).
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base
from app.db.vector_type import PortableVector

# Fixed by the migration (`vector(1536)`); `EMBEDDING_DIMENSIONS` must match.
EMBEDDING_COLUMN_DIMENSIONS = 1536


class EmbeddingChunk(Base):
    """One embedded chunk of a resume."""

    __tablename__ = "embedding_chunks"
    __table_args__ = (
        UniqueConstraint("resume_id", "chunk_index", name="uq_embedding_chunks_resume_index"),
        # Duplicate-chunk guard: identical text is stored once per resume.
        UniqueConstraint("resume_id", "content_hash", name="uq_embedding_chunks_resume_hash"),
        # Lookup used by the embedding cache: reuse a vector for identical text.
        Index(
            "ix_embedding_chunks_cache", "content_hash", "embedding_model", "embedding_dimension"
        ),
        Index("ix_embedding_chunks_resume_section", "resume_id", "section"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resume_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("resumes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    # skills / education / experience / ... (see chunking_service.Section).
    section: Mapped[str] = mapped_column(String(32), nullable=False)
    # Exactly the text that was embedded (contact details already removed).
    chunk_text: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(
        PortableVector(EMBEDDING_COLUMN_DIMENSIONS), nullable=False
    )
    embedding_model: Mapped[str] = mapped_column(String(100), nullable=False)
    embedding_dimension: Mapped[int] = mapped_column(Integer, nullable=False)
    # sha256 of `chunk_text`.
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    # sha256 of the resume text the chunks were derived from, and the chunking
    # algorithm/config version: together with the model they decide whether
    # stored chunks are still current.
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    chunking_version: Mapped[str] = mapped_column(String(64), nullable=False)
    # Section, char length, redaction counts, ... (named `chunk_metadata`
    # because `metadata` is reserved by SQLAlchemy's declarative base).
    chunk_metadata: Mapped[dict[str, Any]] = mapped_column(
        "metadata", JSON().with_variant(JSONB(), "postgresql"), nullable=False, default=dict
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now(), nullable=False
    )
