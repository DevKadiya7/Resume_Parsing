"""ORM model for versioned structured-extraction results.

One row per extraction run of one resume. Rows are append-only: re-running
extraction (different model, new prompt, schema bump, or an explicit
`force`) adds `version = max + 1` rather than overwriting, so earlier
results stay available for comparison and a bad run can be diagnosed.

The resume itself is never modified by an extraction: its PDF stays on
disk and its cleaned text stays cached in `resumes.extracted_text`. This
table only holds *derived* data plus the provenance needed to trust, reuse
or recompute it.
"""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base


class ExtractionMethod(str, enum.Enum):
    LLM = "llm"
    REGEX = "regex"


class ExtractionStatus(str, enum.Enum):
    # The intended pipeline produced the result (LLM when enabled, regex when
    # the LLM is deliberately off).
    COMPLETED = "completed"
    # The LLM was wanted but failed; the regex parser's result was stored
    # instead. `fallback_reason` says why. Never reused as a cache hit, so
    # the next request retries the LLM.
    DEGRADED = "degraded"


class FallbackReason(str, enum.Enum):
    LLM_NOT_CONFIGURED = "llm_not_configured"
    LLM_TIMEOUT = "llm_timeout"
    LLM_PROVIDER_ERROR = "llm_provider_error"
    LLM_INVALID_RESPONSE = "llm_invalid_response"
    LLM_ERROR = "llm_error"


class ResumeExtraction(Base):
    """One versioned extraction result for a resume."""

    __tablename__ = "resume_extractions"
    __table_args__ = (
        UniqueConstraint("resume_id", "version", name="uq_resume_extractions_resume_version"),
        Index("ix_resume_extractions_resume_hash", "resume_id", "content_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    resume_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("resumes.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    # 1, 2, 3 ... per resume. The highest version is the latest attempt.
    version: Mapped[int] = mapped_column(Integer, nullable=False)

    # Plain strings (validated by the enums above) rather than DB enum types:
    # adding a status/reason later then needs no ALTER TYPE.
    extraction_method: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    fallback_reason: Mapped[str | None] = mapped_column(String(32), nullable=True)

    # Chat model that produced the result; NULL for the regex parser.
    model_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Prompt version for LLM rows, parser version for regex rows. Bumping
    # either invalidates reuse and so triggers reprocessing.
    pipeline_version: Mapped[str] = mapped_column(String(50), nullable=False)
    # Version of the `LLMResumeExtraction` JSON shape stored in `extracted_data`.
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False)

    # sha256 of the resume's cleaned text: what the result was derived from.
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source_chars: Mapped[int] = mapped_column(Integer, nullable=False)
    # True when the text exceeded the LLM input cap and was cut.
    truncated: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    # Items the model produced that could not be found in the resume text
    # and were therefore discarded (anti-hallucination guard).
    ungrounded_dropped: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    # The validated `LLMResumeExtraction`, JSON-encoded.
    extracted_data: Mapped[dict] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), nullable=False
    )
    extraction_timestamp: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
