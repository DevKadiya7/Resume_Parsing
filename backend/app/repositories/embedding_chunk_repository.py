"""Data-access layer for resume embedding chunks.

The only module that writes SQL for `embedding_chunks`. PostgreSQL uses
pgvector's `<=>` cosine-distance operator (served by the HNSW index); other
dialects (the SQLite test database) compute the same cosine similarity in
Python so the service logic is testable without a PostgreSQL server. The
PostgreSQL path is exercised separately against a real pgvector database.
"""

import math
import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Float, bindparam, delete, func, insert, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.vector_type import PortableVector
from app.models.embedding_chunk import EMBEDDING_COLUMN_DIMENSIONS, EmbeddingChunk
from app.services.llm.llm_exceptions import EmbeddingConflictError


@dataclass(frozen=True)
class StoredEmbeddingSummary:
    chunk_count: int
    source_hashes: frozenset[str]
    models: frozenset[str]
    dimensions: frozenset[int]
    chunking_versions: frozenset[str]
    sections: dict[str, int]
    last_updated: datetime | None


@dataclass(frozen=True)
class ScoredChunk:
    chunk: EmbeddingChunk
    score: float  # cosine similarity, 1.0 = identical direction


def _cosine(a: list[float], b: list[float]) -> float:
    dot = sum(x * y for x, y in zip(a, b))
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return dot / norm if norm else 0.0


class EmbeddingChunkRepository:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    @property
    def _is_postgresql(self) -> bool:
        return self._db.get_bind().dialect.name == "postgresql"

    async def summary(self, resume_id: uuid.UUID) -> StoredEmbeddingSummary | None:
        result = await self._db.execute(
            select(
                EmbeddingChunk.section,
                EmbeddingChunk.source_hash,
                EmbeddingChunk.embedding_model,
                EmbeddingChunk.embedding_dimension,
                EmbeddingChunk.chunking_version,
                EmbeddingChunk.updated_at,
            ).where(EmbeddingChunk.resume_id == resume_id)
        )
        rows = result.all()
        if not rows:
            return None
        sections: dict[str, int] = {}
        for row in rows:
            sections[row.section] = sections.get(row.section, 0) + 1
        return StoredEmbeddingSummary(
            chunk_count=len(rows),
            source_hashes=frozenset(r.source_hash for r in rows),
            models=frozenset(r.embedding_model for r in rows),
            dimensions=frozenset(r.embedding_dimension for r in rows),
            chunking_versions=frozenset(r.chunking_version for r in rows),
            sections=sections,
            last_updated=max((r.updated_at for r in rows if r.updated_at), default=None),
        )

    async def list_for_resume(self, resume_id: uuid.UUID) -> list[EmbeddingChunk]:
        result = await self._db.execute(
            select(EmbeddingChunk)
            .where(EmbeddingChunk.resume_id == resume_id)
            .order_by(EmbeddingChunk.chunk_index)
        )
        return list(result.scalars().all())

    async def resume_ids_with_chunks(
        self, resume_ids: list[uuid.UUID], *, model: str, dimension: int
    ) -> set[uuid.UUID]:
        """Which of `resume_ids` have stored chunks made with this model and dimension."""
        if not resume_ids:
            return set()
        result = await self._db.execute(
            select(EmbeddingChunk.resume_id)
            .where(
                EmbeddingChunk.resume_id.in_(resume_ids),
                EmbeddingChunk.embedding_model == model,
                EmbeddingChunk.embedding_dimension == dimension,
            )
            .distinct()
        )
        return {row[0] for row in result.all()}

    async def find_cached_vectors(
        self, content_hashes: list[str], *, model: str, dimension: int
    ) -> dict[str, list[float]]:
        if not content_hashes:
            return {}
        result = await self._db.execute(
            select(EmbeddingChunk.content_hash, EmbeddingChunk.embedding)
            .where(
                EmbeddingChunk.content_hash.in_(content_hashes),
                EmbeddingChunk.embedding_model == model,
                EmbeddingChunk.embedding_dimension == dimension,
            )
            .distinct(*([EmbeddingChunk.content_hash] if self._is_postgresql else []))
        )
        found: dict[str, list[float]] = {}
        for content_hash, embedding in result.all():
            found.setdefault(content_hash, embedding)
        return found

    async def replace_chunks(self, resume_id: uuid.UUID, rows: list[dict[str, Any]]) -> None:
        """Atomically swap a resume's chunks for `rows`.

        Delete + insert run in one transaction: any failure rolls back and
        the previous chunks stay exactly as they were.
        """
        try:
            await self._db.execute(
                delete(EmbeddingChunk).where(EmbeddingChunk.resume_id == resume_id)
            )
            if rows:
                await self._db.execute(
                    insert(EmbeddingChunk), [{**row, "resume_id": resume_id} for row in rows]
                )
            await self._db.commit()
        except IntegrityError as exc:
            await self._db.rollback()
            raise EmbeddingConflictError(
                "These embeddings are being regenerated by another request. Try again."
            ) from exc
        except BaseException:
            await self._db.rollback()
            raise

    async def search(
        self,
        query_vector: list[float],
        *,
        model: str,
        dimension: int,
        top_k: int,
        resume_ids: list[uuid.UUID] | None = None,
        sections: list[str] | None = None,
        min_score: float | None = None,
    ) -> list[ScoredChunk]:
        """Nearest chunks by cosine similarity, optionally filtered by metadata.

        Only vectors from the same model and dimension are comparable, so the
        search is always restricted to them.
        """
        conditions = [
            EmbeddingChunk.embedding_model == model,
            EmbeddingChunk.embedding_dimension == dimension,
        ]
        if resume_ids:
            conditions.append(EmbeddingChunk.resume_id.in_(resume_ids))
        if sections:
            conditions.append(EmbeddingChunk.section.in_(sections))

        if self._is_postgresql:
            return await self._search_pgvector(query_vector, conditions, top_k, min_score)
        return await self._search_python(query_vector, conditions, top_k, min_score)

    async def _search_pgvector(
        self, query_vector: list[float], conditions: list[Any], top_k: int, min_score: float | None
    ) -> list[ScoredChunk]:
        distance = EmbeddingChunk.embedding.op("<=>", return_type=Float)(
            bindparam("q", query_vector, type_=PortableVector(EMBEDDING_COLUMN_DIMENSIONS))
        )
        query = select(EmbeddingChunk, distance.label("distance")).where(*conditions)
        if min_score is not None:
            query = query.where(distance <= 1.0 - min_score)
        result = await self._db.execute(
            query.order_by(distance, EmbeddingChunk.chunk_index).limit(top_k)
        )
        return [ScoredChunk(chunk, 1.0 - float(d)) for chunk, d in result.all()]

    async def _search_python(
        self, query_vector: list[float], conditions: list[Any], top_k: int, min_score: float | None
    ) -> list[ScoredChunk]:
        result = await self._db.execute(select(EmbeddingChunk).where(*conditions))
        scored = [
            ScoredChunk(chunk, _cosine(query_vector, chunk.embedding))
            for chunk in result.scalars().all()
        ]
        if min_score is not None:
            scored = [s for s in scored if s.score >= min_score]
        scored.sort(key=lambda s: (-s.score, s.chunk.chunk_index))
        return scored[:top_k]

    async def count(self) -> int:
        result = await self._db.execute(select(func.count()).select_from(EmbeddingChunk))
        return int(result.scalar_one())
