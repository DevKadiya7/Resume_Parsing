"""RAG endpoints (see docs/LLM_RAG_ARCHITECTURE.md, Phase 4).

SECURITY LIMITATION: the application has no authentication or ownership yet
(Phase 7). `resume_ids` only narrows a search - it is not authorization, and any
caller can name any resume id. Questions that name no resume are refused unless
RAG_ALLOW_UNSCOPED_QUERIES is enabled. Treat these endpoints as single-tenant.
"""

from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response

from app.api.deps import get_rag_service
from app.core.config import get_settings
from app.core.rate_limiter import limiter
from app.schemas.rag import (
    RagAskRequest,
    RagAskResponse,
    RagContextChunk,
    RagRetrieveRequest,
    RagRetrieveResponse,
    RagSource,
)
from app.schemas.resume import ErrorResponse
from app.services.llm.prompt_templates import RAG_ANSWER_PROMPT_VERSION
from app.services.llm.rag_service import ContextChunk, RagService, RetrievalResult

settings = get_settings()

router = APIRouter(prefix="/rag", tags=["RAG"])

_ERRORS: dict[int | str, dict[str, Any]] = {
    422: {"model": ErrorResponse, "description": "Invalid request, or no resume_ids given"},
    502: {
        "model": ErrorResponse,
        "description": "Provider failed or answer could not be verified",
    },
    503: {"model": ErrorResponse, "description": "AI features disabled or not configured"},
    504: {"model": ErrorResponse, "description": "Provider timed out"},
}

_SCOPE_NOTE = (
    "`resume_ids` limits which resumes are searched; it is **not authorization** - the "
    "service has no authentication yet, so any caller may name any resume. Omitting "
    "`resume_ids` (searching every resume) is rejected unless `RAG_ALLOW_UNSCOPED_QUERIES` "
    "is enabled. Unknown ids and resumes without embeddings are reported together in "
    "`resume_ids_without_embeddings`."
)


def _source(item: ContextChunk) -> dict[str, Any]:
    return {
        "source_id": item.source_id,
        "resume_id": item.chunk.resume_id,
        "chunk_id": item.chunk.id,
        "chunk_index": item.chunk.chunk_index,
        "section": item.chunk.section,
        "score": round(item.score, 6),
    }


def _retrieval_fields(result: RetrievalResult) -> dict[str, Any]:
    return {
        "retrieved_count": result.retrieved_count,
        "context_chars": result.context_chars,
        "context_truncated": result.truncated,
        "resume_ids_without_embeddings": result.without_embeddings,
        "embedding_model": result.embedding_model,
    }


@router.post(
    "/retrieve",
    response_model=RagRetrieveResponse,
    summary="Retrieve the resume context a question would be answered from",
    description=(
        "Embeds the question, finds the nearest stored resume chunks (cosine similarity, "
        "`top_k`, `min_score`, optional resume/section filters) and assembles them within "
        "the context budget, in rank order, as numbered sources. No chat model is called. "
        + _SCOPE_NOTE
    ),
    responses=_ERRORS,
)
@limiter.limit(settings.RATE_LIMIT_RAG)
async def retrieve_context(
    request: Request,
    response: Response,
    body: RagRetrieveRequest,
    service: Annotated[RagService, Depends(get_rag_service)],
) -> RagRetrieveResponse:
    result = await service.retrieve(
        body.question,
        resume_ids=body.resume_ids,
        sections=[s.value for s in body.sections] if body.sections else None,
        top_k=body.top_k,
        min_score=body.min_score,
        max_context_chars=body.max_context_chars,
    )
    return RagRetrieveResponse(
        query_cached=result.query_cached,
        chunks=[
            RagContextChunk(**_source(item), text=item.chunk.chunk_text) for item in result.chunks
        ],
        **_retrieval_fields(result),
    )


@router.post(
    "/ask",
    response_model=RagAskResponse,
    summary="Answer a question from resume content, with source references",
    description=(
        "Retrieves context as `/rag/retrieve` does, then asks the chat model to answer "
        "using only those sources. The answer is returned only if it validates and cites "
        "sources that were actually provided; `sources` lists exactly the cited chunks "
        "(resume, chunk, section, relevance score). `status` is `answered`, "
        "`insufficient_context` (sources retrieved, none answers the question) or "
        "`no_context` (nothing above `min_score`; the chat model is not called). "
        "Contact details are not embedded, so they cannot appear in answers. " + _SCOPE_NOTE
    ),
    responses=_ERRORS,
)
@limiter.limit(settings.RATE_LIMIT_RAG)
async def ask_question(
    request: Request,
    response: Response,
    body: RagAskRequest,
    service: Annotated[RagService, Depends(get_rag_service)],
) -> RagAskResponse:
    result = await service.ask(
        body.question,
        resume_ids=body.resume_ids,
        sections=[s.value for s in body.sections] if body.sections else None,
        top_k=body.top_k,
        min_score=body.min_score,
        max_context_chars=body.max_context_chars,
    )
    return RagAskResponse(
        status=result.status,
        answer=result.answer,
        sources=[RagSource(**_source(item)) for item in result.sources],
        chat_model=result.chat_model,
        prompt_version=RAG_ANSWER_PROMPT_VERSION,
        **_retrieval_fields(result.retrieval),
    )
