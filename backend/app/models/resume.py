"""ORM model for uploaded resumes."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import BigInteger, DateTime
from sqlalchemy import Enum as SAEnum
from sqlalchemy import LargeBinary, String, Text, Uuid, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.database import Base


class ResumeStatus(str, enum.Enum):
    """Lifecycle status of an uploaded resume.

    Phase 1 only ever writes UPLOADED (on success) or FAILED (on a
    storage/persistence error). Parsing-related statuses are intentionally
    out of scope until Phase 2.
    """

    UPLOADED = "UPLOADED"
    FAILED = "FAILED"


class Resume(Base):
    """A resume file uploaded by a user, along with its storage metadata."""

    __tablename__ = "resumes"

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False, index=True)
    stored_filename: Mapped[str] = mapped_column(
        String(255), nullable=False, unique=True, index=True
    )
    storage_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    file_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    content_type: Mapped[str] = mapped_column(String(127), nullable=False)
    status: Mapped[ResumeStatus] = mapped_column(
        SAEnum(ResumeStatus, name="resume_status"),
        nullable=False,
        default=ResumeStatus.UPLOADED,
        index=True,
    )
    # Cached output of text_extractor.extract_text(), populated lazily the
    # first time /classify or /match actually needs this resume's text.
    # NULL until then — never populated by upload or parse, which don't need
    # it. Extraction is deterministic over the same PDF bytes and this file
    # is never edited in place, so once set this value never goes stale;
    # there is no invalidation path to build. Measured motivation: at 1,000
    # resumes, re-reading + re-extracting every PDF on every /match request
    # cost ~15.5s; reusing this column instead of recomputing costs ~0.
    extracted_text: Mapped[str | None] = mapped_column(Text, nullable=True)
    # Dense float32 TF-IDF vector for this resume, raw-bytes-serialized
    # (`array.astype("float32").tobytes()` / `np.frombuffer(..., dtype="float32")`
    # to round-trip) — computed from `extracted_text` using the classifier's
    # already-loaded vectorizer (see MLModelService.vectorize), cached the
    # same way and for the same reason as `extracted_text` above. Plain
    # `LargeBinary` rather than pgvector/an ARRAY column: it stays portable
    # across the Postgres used in production and the SQLite used in tests,
    # and at this project's scale a handful of float32 arrays loaded into
    # Python and compared with scikit-learn's cosine_similarity is simpler
    # than standing up a real vector index for no measured benefit yet.
    resume_vector: Mapped[bytes | None] = mapped_column(LargeBinary, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=func.now(),
        nullable=False,
    )
