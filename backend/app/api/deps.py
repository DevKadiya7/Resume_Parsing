"""FastAPI dependency providers wiring the layers together.

Kept separate from the route modules so the DI graph (session ->
repository -> service) is defined in one obvious place.
"""

import threading
from typing import Annotated

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import Settings, get_settings
from app.db.database import get_db
from app.repositories.embedding_chunk_repository import EmbeddingChunkRepository
from app.repositories.parsed_resume_repository import ParsedResumeRepository
from app.repositories.resume_extraction_repository import ResumeExtractionRepository
from app.repositories.resume_repository import ResumeRepository
from app.services.chunking_service import ChunkingConfig, ChunkingService
from app.services.llm.embedding_cache_service import EmbeddingCacheService, QueryEmbeddingCache
from app.services.llm.embedding_provider import LLMEmbeddingProvider
from app.services.llm.embedding_service import EmbeddingService
from app.services.llm.extraction_service import ExtractionService
from app.services.llm.llm_service import LLMService, build_llm_service
from app.services.llm.rag_service import RagService
from app.services.ml_model_service import MLModelService
from app.services.parser_service import ParserService
from app.services.resume_classification_service import ResumeClassificationService
from app.services.resume_management_service import ResumeManagementService
from app.services.resume_matching_service import ResumeMatchingService
from app.services.resume_parsing_service import ResumeParsingService
from app.services.upload_service import UploadService


def get_resume_repository(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ResumeRepository:
    return ResumeRepository(db)


def get_parsed_resume_repository(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ParsedResumeRepository:
    return ParsedResumeRepository(db)


def get_upload_service(
    repository: Annotated[ResumeRepository, Depends(get_resume_repository)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> UploadService:
    return UploadService(repository=repository, settings=settings)


def get_parser_service() -> ParserService:
    return ParserService()


def get_resume_parsing_service(
    resume_repository: Annotated[ResumeRepository, Depends(get_resume_repository)],
    parsed_resume_repository: Annotated[
        ParsedResumeRepository, Depends(get_parsed_resume_repository)
    ],
    parser_service: Annotated[ParserService, Depends(get_parser_service)],
) -> ResumeParsingService:
    return ResumeParsingService(
        resume_repository=resume_repository,
        parsed_resume_repository=parsed_resume_repository,
        parser_service=parser_service,
    )


def get_resume_management_service(
    resume_repository: Annotated[ResumeRepository, Depends(get_resume_repository)],
    parsed_resume_repository: Annotated[
        ParsedResumeRepository, Depends(get_parsed_resume_repository)
    ],
) -> ResumeManagementService:
    return ResumeManagementService(
        resume_repository=resume_repository,
        parsed_resume_repository=parsed_resume_repository,
    )


# The classification model is process-wide state, unlike every other service
# here, which is cheap to rebuild per request. `MLModelService` caches ~2.7 MB
# of unpickled artifacts internally, so a fresh instance per request would
# reload them every time and defeat the point of lazy caching. One instance is
# therefore held for the process lifetime; constructing it does no I/O, and the
# artifacts load on the first prediction.
_ml_model_service: MLModelService | None = None
_ml_model_service_lock = threading.Lock()


def get_ml_model_service(
    settings: Annotated[Settings, Depends(get_settings)],
) -> MLModelService:
    """Return the process-wide model service, creating it on first use."""
    global _ml_model_service

    if _ml_model_service is None:
        with _ml_model_service_lock:
            if _ml_model_service is None:
                _ml_model_service = MLModelService(
                    artifacts_directory=settings.ML_ARTIFACTS_DIRECTORY,
                    strict_version_check=settings.ML_STRICT_VERSION_CHECK,
                )
    return _ml_model_service


def reset_ml_model_service() -> None:
    """Drop the cached model service. Test-support only.

    Tests need to point the service at different artifact directories
    (missing, corrupted, valid) within one process; without this the first
    test's instance would be reused by all the others.
    """
    global _ml_model_service
    with _ml_model_service_lock:
        _ml_model_service = None


def get_resume_classification_service(
    resume_repository: Annotated[ResumeRepository, Depends(get_resume_repository)],
    ml_model_service: Annotated[MLModelService, Depends(get_ml_model_service)],
) -> ResumeClassificationService:
    return ResumeClassificationService(
        resume_repository=resume_repository,
        ml_model_service=ml_model_service,
    )


def get_resume_matching_service(
    resume_repository: Annotated[ResumeRepository, Depends(get_resume_repository)],
    ml_model_service: Annotated[MLModelService, Depends(get_ml_model_service)],
) -> ResumeMatchingService:
    return ResumeMatchingService(
        resume_repository=resume_repository,
        ml_model_service=ml_model_service,
    )


# Like the ML model, the LLM service is process-wide: it owns a pooled HTTP
# client that should be reused, not rebuilt per request. Construction does no
# network I/O, and with LLM_ENABLED=false it never makes any.
_llm_service: LLMService | None = None
_llm_service_lock = threading.Lock()


def get_llm_service(
    settings: Annotated[Settings, Depends(get_settings)],
) -> LLMService:
    """Return the process-wide LLM service, creating it on first use."""
    global _llm_service

    if _llm_service is None:
        with _llm_service_lock:
            if _llm_service is None:
                _llm_service = build_llm_service(settings)
    return _llm_service


def reset_llm_service() -> None:
    """Drop the cached LLM service. Test-support only."""
    global _llm_service
    with _llm_service_lock:
        _llm_service = None


async def shutdown_llm_service() -> None:
    """Close the LLM service's HTTP client, if one was ever created."""
    service = _llm_service
    if service is not None:
        await service.aclose()


def get_resume_extraction_repository(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> ResumeExtractionRepository:
    return ResumeExtractionRepository(db)


def get_extraction_service(
    resume_repository: Annotated[ResumeRepository, Depends(get_resume_repository)],
    extraction_repository: Annotated[
        ResumeExtractionRepository, Depends(get_resume_extraction_repository)
    ],
    parsed_resume_repository: Annotated[
        ParsedResumeRepository, Depends(get_parsed_resume_repository)
    ],
    parser_service: Annotated[ParserService, Depends(get_parser_service)],
    llm_service: Annotated[LLMService, Depends(get_llm_service)],
) -> ExtractionService:
    return ExtractionService(
        resume_repository=resume_repository,
        extraction_repository=extraction_repository,
        parsed_resume_repository=parsed_resume_repository,
        parser_service=parser_service,
        llm_service=llm_service,
    )


# --- Embeddings (Phase 3) ---------------------------------------------------

# Process-wide so repeated job descriptions / queries are not re-embedded by
# every request-scoped service instance.
_query_embedding_cache: QueryEmbeddingCache | None = None
_query_embedding_cache_lock = threading.Lock()


def get_query_embedding_cache(
    settings: Annotated[Settings, Depends(get_settings)],
) -> QueryEmbeddingCache:
    global _query_embedding_cache
    if _query_embedding_cache is None:
        with _query_embedding_cache_lock:
            if _query_embedding_cache is None:
                _query_embedding_cache = QueryEmbeddingCache(settings.EMBEDDING_QUERY_CACHE_SIZE)
    return _query_embedding_cache


def reset_query_embedding_cache() -> None:
    """Drop the transient embedding cache. Test-support only."""
    global _query_embedding_cache
    with _query_embedding_cache_lock:
        _query_embedding_cache = None


def get_embedding_chunk_repository(
    db: Annotated[AsyncSession, Depends(get_db)],
) -> EmbeddingChunkRepository:
    return EmbeddingChunkRepository(db)


def get_embedding_service(
    resume_repository: Annotated[ResumeRepository, Depends(get_resume_repository)],
    chunk_repository: Annotated[EmbeddingChunkRepository, Depends(get_embedding_chunk_repository)],
    llm_service: Annotated[LLMService, Depends(get_llm_service)],
    query_cache: Annotated[QueryEmbeddingCache, Depends(get_query_embedding_cache)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> EmbeddingService:
    return EmbeddingService(
        resume_repository=resume_repository,
        chunk_repository=chunk_repository,
        provider=LLMEmbeddingProvider(
            llm_service,
            dimensions=settings.EMBEDDING_DIMENSIONS,
            batch_size=settings.EMBEDDING_BATCH_SIZE,
        ),
        chunker=ChunkingService(
            ChunkingConfig(
                chunk_size=settings.CHUNK_SIZE_CHARS, overlap=settings.CHUNK_OVERLAP_CHARS
            )
        ),
        cache=EmbeddingCacheService(chunk_repository, query_cache),
        max_chunks_per_resume=settings.EMBEDDING_MAX_CHUNKS_PER_RESUME,
    )


def get_rag_service(
    embedding_service: Annotated[EmbeddingService, Depends(get_embedding_service)],
    chunk_repository: Annotated[EmbeddingChunkRepository, Depends(get_embedding_chunk_repository)],
    llm_service: Annotated[LLMService, Depends(get_llm_service)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> RagService:
    return RagService(
        embedding_service=embedding_service,
        chunk_repository=chunk_repository,
        llm_service=llm_service,
        top_k=settings.RAG_TOP_K,
        min_score=settings.RAG_MIN_SCORE,
        max_context_chars=settings.RAG_MAX_CONTEXT_CHARS,
        max_question_chars=settings.RAG_MAX_QUESTION_CHARS,
        max_resume_ids=settings.RAG_MAX_RESUME_IDS,
        max_answer_chars=settings.RAG_MAX_ANSWER_CHARS,
        allow_unscoped=settings.RAG_ALLOW_UNSCOPED_QUERIES,
    )
