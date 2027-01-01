"""Embedding endpoints (see docs/LLM_RAG_ARCHITECTURE.md, Phase 3).

Embeddings need a configured provider: unlike extraction there is no
meaningful non-LLM fallback, so with `LLM_ENABLED=false` the generating and
searching endpoints answer 503 (the status endpoint always works).
"""

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response, status

from app.api.deps import get_embedding_service
from app.core.config import get_settings
from app.core.logger import get_logger
from app.core.rate_limiter import limiter
from app.schemas.embedding import (
    EmbeddingSearchHit,
    EmbeddingSearchRequest,
    EmbeddingSearchResponse,
    EmbeddingStatusResponse,
    GenerateResumeEmbeddingsRequest,
    JobEmbeddingRequest,
    JobEmbeddingResponse,
    ResumeEmbeddingResponse,
)
from app.schemas.resume import ErrorResponse
from app.services.llm.embedding_service import EmbeddingService

logger = get_logger(__name__)
settings = get_settings()

router = APIRouter(prefix="/embeddings", tags=["Embeddings"])

_ERRORS: dict[int | str, dict[str, Any]] = {
    503: {"model": ErrorResponse, "description": "AI features disabled or not configured"},
    502: {"model": ErrorResponse, "description": "Embedding provider failed"},
    504: {"model": ErrorResponse, "description": "Embedding provider timed out"},
}


@router.post(
    "/resumes/{resume_id}/generate",
    response_model=ResumeEmbeddingResponse,
    summary="Generate (or reuse) embeddings for a resume",
    description=(
        "Splits the resume into sections and chunks, removes contact details, embeds the "
        "chunks and stores them for semantic retrieval. Idempotent: if the resume text, "
        "embedding model and chunking version are unchanged the stored embeddings are "
        "returned (`reused: true`) without calling the provider. A failure leaves any "
        "existing embeddings untouched."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Resume not found"},
        409: {"model": ErrorResponse, "description": "Concurrent regeneration"},
        422: {"model": ErrorResponse, "description": "No embeddable text / unreadable PDF"},
        **_ERRORS,
    },
)
@limiter.limit(settings.RATE_LIMIT_EMBEDDINGS)
async def generate_resume_embeddings(
    request: Request,
    response: Response,
    resume_id: uuid.UUID,
    service: Annotated[EmbeddingService, Depends(get_embedding_service)],
    body: GenerateResumeEmbeddingsRequest | None = None,
) -> ResumeEmbeddingResponse:
    force = body.force if body else False
    result = await service.generate_for_resume(resume_id, force=force)
    return ResumeEmbeddingResponse(
        resume_id=result.resume_id,
        status="reused" if result.reused else "generated",
        reused=result.reused,
        chunk_count=result.chunk_count,
        embedding_model=service.provider.model,
        embedding_dimension=service.provider.dimensions,
        chunking_version=result.chunking_version,
        sections=result.sections,
        chunks_from_cache=result.chunks_from_cache,
        chunks_embedded=result.chunks_embedded,
        duplicate_chunks_dropped=result.duplicates_dropped,
    )


@router.post(
    "/jobs/generate",
    response_model=JobEmbeddingResponse,
    summary="Embed a job description",
    description=(
        "Embeds a job description (contact details removed) with the same model and "
        "dimension as resume chunks. Job descriptions are not stored; repeated identical "
        "text is served from an in-process cache. The vector is only returned when "
        "`include_vector` is true."
    ),
    responses={422: {"model": ErrorResponse, "description": "Invalid request"}, **_ERRORS},
)
@limiter.limit(settings.RATE_LIMIT_EMBEDDINGS)
async def generate_job_embedding(
    request: Request,
    response: Response,
    body: JobEmbeddingRequest,
    service: Annotated[EmbeddingService, Depends(get_embedding_service)],
) -> JobEmbeddingResponse:
    embedded = await service.embed_query(body.description)
    return JobEmbeddingResponse(
        content_hash=embedded.content_hash,
        embedding_model=service.provider.model,
        embedding_dimension=service.provider.dimensions,
        cached=embedded.cached,
        embedding=embedded.vector if body.include_vector else None,
    )


@router.get(
    "/resumes/{resume_id}/status",
    response_model=EmbeddingStatusResponse,
    summary="Embedding status of a resume",
    description=(
        "`not_generated`, `ready`, or `stale` (stored embeddings were made with a different "
        "model, dimension or chunking version than the current configuration)."
    ),
    responses={404: {"model": ErrorResponse, "description": "Resume not found"}},
)
async def get_embedding_status(
    resume_id: uuid.UUID,
    service: Annotated[EmbeddingService, Depends(get_embedding_service)],
) -> EmbeddingStatusResponse:
    result = await service.status(resume_id)
    return EmbeddingStatusResponse(
        resume_id=result.resume_id,
        status=result.status,
        chunk_count=result.chunk_count,
        embedding_model=result.embedding_model,
        embedding_dimension=result.embedding_dimension,
        chunking_version=result.chunking_version,
        sections=result.sections or {},
        stale_reasons=result.stale_reasons or [],
        last_generated_at=result.last_generated_at,
    )


@router.post(
    "/search",
    response_model=EmbeddingSearchResponse,
    status_code=status.HTTP_200_OK,
    summary="Semantic search over embedded resume chunks",
    description=(
        "Embeds `query` and returns the nearest stored chunks by cosine similarity, "
        "optionally restricted to given resumes and/or sections. Only resumes whose "
        "embeddings were generated with the current model can match. This is raw "
        "retrieval - no answer generation."
    ),
    responses={422: {"model": ErrorResponse, "description": "Invalid request"}, **_ERRORS},
)
@limiter.limit(settings.RATE_LIMIT_EMBEDDINGS)
async def search_embeddings(
    request: Request,
    response: Response,
    body: EmbeddingSearchRequest,
    service: Annotated[EmbeddingService, Depends(get_embedding_service)],
) -> EmbeddingSearchResponse:
    result = await service.search(
        body.query,
        top_k=body.top_k,
        resume_ids=body.resume_ids,
        sections=[s.value for s in body.sections] if body.sections else None,
        min_score=body.min_score,
    )
    return EmbeddingSearchResponse(
        query_cached=result.query_cached,
        embedding_model=result.model,
        results=[
            EmbeddingSearchHit(
                chunk_id=hit.chunk.id,
                resume_id=hit.chunk.resume_id,
                chunk_index=hit.chunk.chunk_index,
                section=hit.chunk.section,
                text=hit.chunk.chunk_text,
                score=round(hit.score, 6),
                metadata=hit.chunk.chunk_metadata,
            )
            for hit in result.hits
        ],
    )
