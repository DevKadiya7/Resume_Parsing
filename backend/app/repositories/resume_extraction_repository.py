"""Data-access layer for versioned resume extractions."""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.resume_extraction import ExtractionStatus, ResumeExtraction

_MAX_VERSION_ATTEMPTS = 3


class ResumeExtractionRepository:
    """Persistence operations for `ResumeExtraction` rows (append-only)."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def get_latest(self, resume_id: uuid.UUID) -> ResumeExtraction | None:
        result = await self._db.execute(
            select(ResumeExtraction)
            .where(ResumeExtraction.resume_id == resume_id)
            .order_by(ResumeExtraction.version.desc())
            .limit(1)
        )
        return result.scalar_one_or_none()

    async def list_for_resume(self, resume_id: uuid.UUID) -> list[ResumeExtraction]:
        result = await self._db.execute(
            select(ResumeExtraction)
            .where(ResumeExtraction.resume_id == resume_id)
            .order_by(ResumeExtraction.version.asc())
        )
        return list(result.scalars().all())

    async def find_reusable(
        self,
        *,
        resume_id: uuid.UUID,
        content_hash: str,
        extraction_method: str,
        model_name: str | None,
        pipeline_version: str,
        schema_version: int,
    ) -> ResumeExtraction | None:
        """Newest result that would be identical to a fresh run, or `None`.

        "Identical" means: same source text, same method, same model, same
        prompt/parser version, same schema version, and a `completed`
        status. A `degraded` row (LLM failed, regex stored) never matches,
        so a later request retries the LLM instead of serving the fallback.
        """
        query = select(ResumeExtraction).where(
            ResumeExtraction.resume_id == resume_id,
            ResumeExtraction.content_hash == content_hash,
            ResumeExtraction.extraction_method == extraction_method,
            ResumeExtraction.pipeline_version == pipeline_version,
            ResumeExtraction.schema_version == schema_version,
            ResumeExtraction.status == ExtractionStatus.COMPLETED.value,
        )
        if model_name is None:
            query = query.where(ResumeExtraction.model_name.is_(None))
        else:
            query = query.where(ResumeExtraction.model_name == model_name)
        result = await self._db.execute(query.order_by(ResumeExtraction.version.desc()).limit(1))
        return result.scalar_one_or_none()

    async def create_next_version(self, resume_id: uuid.UUID, **fields: Any) -> ResumeExtraction:
        """Insert a row as `max(version) + 1`, retrying if another writer took that number.

        The `(resume_id, version)` unique constraint is the authority: if two
        writers pick the same number, one gets an `IntegrityError` and retries
        with a fresh maximum rather than failing or overwriting.
        """
        for attempt in range(_MAX_VERSION_ATTEMPTS):
            current = await self._db.execute(
                select(func.max(ResumeExtraction.version)).where(
                    ResumeExtraction.resume_id == resume_id
                )
            )
            record = ResumeExtraction(
                resume_id=resume_id, version=(current.scalar() or 0) + 1, **fields
            )
            self._db.add(record)
            try:
                await self._db.commit()
            except IntegrityError:
                await self._db.rollback()
                if attempt == _MAX_VERSION_ATTEMPTS - 1:
                    raise
                continue
            await self._db.refresh(record)
            return record
        raise RuntimeError("unreachable")  # pragma: no cover
