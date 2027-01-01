"""Resume embedding pipeline and similarity search.

    resume -> cached text -> semantic chunks (contact details removed)
           -> reuse stored vectors for unchanged text -> embed the rest
           -> validate every vector -> replace the resume's chunks atomically

Guarantees
----------
* Nothing is written until every vector has been generated and validated, and
  the write is one transaction: a provider failure, timeout, bad dimension or
  database error leaves the resume's previous embeddings exactly as they were.
* Idempotent: stored embeddings are reused (no provider call) when the resume
  text, embedding model, dimension and chunking version are all unchanged.
  Changing any of them regenerates.
* Resume rows, PDFs, cached text, TF-IDF vectors and extraction records are
  only ever read.
* Concurrent identical requests for one resume are serialised in-process.
"""

import asyncio
import uuid
import weakref
from dataclasses import dataclass

from app.core.logger import get_logger
from app.exceptions.custom_exceptions import ResumeNotFoundException
from app.models.embedding_chunk import EMBEDDING_COLUMN_DIMENSIONS
from app.repositories.embedding_chunk_repository import EmbeddingChunkRepository, ScoredChunk
from app.repositories.resume_repository import ResumeRepository
from app.services.chunking_service import ChunkingService, redact_contact_details, sha256_hex
from app.services.llm.embedding_cache_service import EmbeddingCacheService
from app.services.llm.embedding_provider import EmbeddingProvider
from app.services.llm.llm_exceptions import EmbeddingConfigurationError, NoEmbeddableContentError
from app.services.resume_text_cache import get_or_extract_text

logger = get_logger(__name__)

_locks: "weakref.WeakValueDictionary[uuid.UUID, asyncio.Lock]" = weakref.WeakValueDictionary()


def _lock_for(resume_id: uuid.UUID) -> asyncio.Lock:
    lock = _locks.get(resume_id)
    if lock is None:
        lock = asyncio.Lock()
        _locks[resume_id] = lock
    return lock


@dataclass
class GenerationResult:
    resume_id: uuid.UUID
    reused: bool
    chunk_count: int
    sections: dict[str, int]
    chunking_version: str
    chunks_from_cache: int = 0
    chunks_embedded: int = 0
    duplicates_dropped: int = 0


@dataclass
class StatusResult:
    resume_id: uuid.UUID
    status: str
    chunk_count: int = 0
    embedding_model: str | None = None
    embedding_dimension: int | None = None
    chunking_version: str | None = None
    sections: dict[str, int] | None = None
    stale_reasons: list[str] | None = None
    last_generated_at: object | None = None


@dataclass
class QueryEmbedding:
    content_hash: str
    vector: list[float]
    cached: bool


@dataclass
class SearchResult:
    hits: list[ScoredChunk]
    query_cached: bool
    model: str


class EmbeddingService:
    def __init__(
        self,
        *,
        resume_repository: ResumeRepository,
        chunk_repository: EmbeddingChunkRepository,
        provider: EmbeddingProvider,
        chunker: ChunkingService,
        cache: EmbeddingCacheService,
        max_chunks_per_resume: int,
    ) -> None:
        self._resumes = resume_repository
        self._chunks = chunk_repository
        self._provider = provider
        self._chunker = chunker
        self._cache = cache
        self._max_chunks = max_chunks_per_resume

    # -- resume embeddings --------------------------------------------------

    async def generate_for_resume(
        self, resume_id: uuid.UUID, *, force: bool = False
    ) -> GenerationResult:
        resume = await self._resumes.get_by_id(resume_id)
        if resume is None:
            raise ResumeNotFoundException("Resume not found.")
        if self._provider.dimensions != EMBEDDING_COLUMN_DIMENSIONS:
            logger.error(
                "EMBEDDING_DIMENSIONS=%d does not match the database column (%d)",
                self._provider.dimensions,
                EMBEDDING_COLUMN_DIMENSIONS,
            )
            raise EmbeddingConfigurationError(
                "Embedding settings do not match the database schema."
            )

        async with _lock_for(resume_id):
            text = await get_or_extract_text(resume, self._resumes)
            chunking = self._chunker.chunk(text)
            chunks = chunking.chunks
            if not chunks:
                raise NoEmbeddableContentError("This resume has no text that can be embedded.")
            if len(chunks) > self._max_chunks:
                raise NoEmbeddableContentError("This resume is too large to embed.")

            model = self._provider.model
            dimension = self._provider.dimensions
            version = self._chunker.config.version
            sections: dict[str, int] = {}
            for chunk in chunks:
                sections[chunk.section.value] = sections.get(chunk.section.value, 0) + 1

            if not force:
                existing = await self._chunks.summary(resume_id)
                if (
                    existing is not None
                    and existing.source_hashes == {chunking.source_hash}
                    and existing.models == {model}
                    and existing.dimensions == {dimension}
                    and existing.chunking_versions == {version}
                    and existing.chunk_count == len(chunks)
                ):
                    return GenerationResult(
                        resume_id=resume_id,
                        reused=True,
                        chunk_count=existing.chunk_count,
                        sections=existing.sections,
                        chunking_version=version,
                        duplicates_dropped=chunking.duplicates_dropped,
                    )

            hashes = [chunk.content_hash for chunk in chunks]
            cached = (
                {}
                if force
                else await self._cache.get_stored(hashes, model=model, dimension=dimension)
            )
            missing = [chunk for chunk in chunks if chunk.content_hash not in cached]
            # Raises before anything is written if the provider fails or
            # returns a bad vector; the old rows are still in place.
            fresh = await self._provider.embed([chunk.text for chunk in missing])
            vectors = dict(cached)
            vectors.update({c.content_hash: v for c, v in zip(missing, fresh)})

            rows = [
                {
                    "chunk_index": chunk.index,
                    "section": chunk.section.value,
                    "chunk_text": chunk.text,
                    "embedding": vectors[chunk.content_hash],
                    "embedding_model": model,
                    "embedding_dimension": dimension,
                    "content_hash": chunk.content_hash,
                    "source_hash": chunking.source_hash,
                    "chunking_version": version,
                    "chunk_metadata": chunk.metadata,
                }
                for chunk in chunks
            ]
            await self._chunks.replace_chunks(resume_id, rows)

        logger.info(
            "Resume embeddings stored: resume_id=%s chunks=%d embedded=%d from_cache=%d model=%s",
            resume_id,
            len(rows),
            len(missing),
            len(chunks) - len(missing),
            model,
        )
        return GenerationResult(
            resume_id=resume_id,
            reused=False,
            chunk_count=len(rows),
            sections=sections,
            chunking_version=version,
            chunks_from_cache=len(chunks) - len(missing),
            chunks_embedded=len(missing),
            duplicates_dropped=chunking.duplicates_dropped,
        )

    async def status(self, resume_id: uuid.UUID) -> StatusResult:
        """Report stored embeddings and whether they match the current configuration.

        Reads only the embedding table, so it can tell *configuration* drift
        (model, dimension, chunking version) but not a changed resume text -
        uploaded resumes are immutable, so that does not occur; `force`
        regeneration recomputes from text regardless.
        """
        if await self._resumes.get_by_id(resume_id) is None:
            raise ResumeNotFoundException("Resume not found.")
        summary = await self._chunks.summary(resume_id)
        if summary is None:
            return StatusResult(resume_id=resume_id, status="not_generated")

        reasons: list[str] = []
        if summary.models != {self._provider.model}:
            reasons.append("embedding_model_changed")
        if summary.dimensions != {self._provider.dimensions}:
            reasons.append("embedding_dimension_changed")
        if summary.chunking_versions != {self._chunker.config.version}:
            reasons.append("chunking_version_changed")
        if len(summary.source_hashes) > 1:
            reasons.append("inconsistent_source")
        return StatusResult(
            resume_id=resume_id,
            status="stale" if reasons else "ready",
            chunk_count=summary.chunk_count,
            embedding_model=sorted(summary.models)[0],
            embedding_dimension=sorted(summary.dimensions)[0],
            chunking_version=sorted(summary.chunking_versions)[0],
            sections=summary.sections,
            stale_reasons=reasons,
            last_generated_at=summary.last_updated,
        )

    # -- job descriptions and queries ---------------------------------------

    async def embed_query(self, text: str) -> QueryEmbedding:
        """Embed a job description or search query (contact details removed, cached)."""
        cleaned, _ = redact_contact_details(text.strip())
        content_hash = sha256_hex(cleaned)
        model, dimension = self._provider.model, self._provider.dimensions
        hit = self._cache.get_query(content_hash, model=model, dimension=dimension)
        if hit is not None:
            return QueryEmbedding(content_hash, hit, cached=True)
        (vector,) = await self._provider.embed([cleaned])
        self._cache.put_query(content_hash, vector, model=model, dimension=dimension)
        return QueryEmbedding(content_hash, vector, cached=False)

    async def search(
        self,
        query: str,
        *,
        top_k: int,
        resume_ids: list[uuid.UUID] | None = None,
        sections: list[str] | None = None,
        min_score: float | None = None,
    ) -> SearchResult:
        embedded = await self.embed_query(query)
        hits = await self._chunks.search(
            embedded.vector,
            model=self._provider.model,
            dimension=self._provider.dimensions,
            top_k=top_k,
            resume_ids=resume_ids,
            sections=sections,
            min_score=min_score,
        )
        return SearchResult(hits=hits, query_cached=embedded.cached, model=self._provider.model)

    @property
    def provider(self) -> EmbeddingProvider:
        return self._provider
