"""LLM-powered endpoints (see docs/LLM_RAG_ARCHITECTURE.md).

Works with or without an LLM: when `LLM_ENABLED=false` (the default) the
regex parser produces the result, so these endpoints never depend on an
external service being configured.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from app.api.deps import get_extraction_service
from app.core.config import get_settings
from app.core.logger import get_logger
from app.core.rate_limiter import limiter
from app.models.resume_extraction import ExtractionMethod, ExtractionStatus, FallbackReason
from app.schemas.llm_extraction import ExtractionResponse, ParseResumeLLMRequest
from app.schemas.resume import ErrorResponse
from app.services.llm.extraction_service import ExtractionResult, ExtractionService

logger = get_logger(__name__)
settings = get_settings()

router = APIRouter(prefix="/llm", tags=["LLM"])


def _to_response(result: ExtractionResult) -> ExtractionResponse:
    record = result.record
    return ExtractionResponse(
        resume_id=record.resume_id,
        extraction_id=record.id,
        version=record.version,
        extraction_method=ExtractionMethod(record.extraction_method),
        status=ExtractionStatus(record.status),
        fallback_reason=FallbackReason(record.fallback_reason) if record.fallback_reason else None,
        model_name=record.model_name,
        pipeline_version=record.pipeline_version,
        schema_version=record.schema_version,
        extraction_timestamp=record.extraction_timestamp,
        reused=result.reused,
        truncated=record.truncated,
        ungrounded_dropped=record.ungrounded_dropped,
        data=result.data,
        parsed=result.parsed,
        saved_to_parsed_tables=result.saved_to_parsed_tables,
        parsed_tables_skipped_reason=result.parsed_tables_skipped_reason,
    )


@router.post(
    "/parse-resume",
    response_model=ExtractionResponse,
    status_code=status.HTTP_200_OK,
    summary="Extract structured data from a resume with an LLM",
    description=(
        "Extracts candidate information from an uploaded resume and stores it as a new "
        "versioned result. If `LLM_ENABLED` is false, or the LLM is unavailable, times out "
        "or answers malformed output, the existing regex parser is used instead and the "
        "response says so (`extraction_method`, `status`, `fallback_reason`). An identical "
        "earlier result is returned (`reused: true`) rather than recomputed unless "
        "`force` is set. The original PDF and its text are never modified."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Resume not found"},
        422: {"model": ErrorResponse, "description": "Corrupted, encrypted, or empty PDF"},
        500: {"model": ErrorResponse, "description": "Stored file missing or persistence failure"},
    },
)
@limiter.limit(settings.RATE_LIMIT_LLM)
async def parse_resume_with_llm(
    request: Request,
    response: Response,
    body: ParseResumeLLMRequest,
    extraction_service: Annotated[ExtractionService, Depends(get_extraction_service)],
) -> ExtractionResponse:
    logger.info(
        "LLM parse request: resume_id=%s force=%s save_to_parsed_tables=%s",
        body.resume_id,
        body.force,
        body.save_to_parsed_tables,
    )
    result = await extraction_service.extract(
        body.resume_id, force=body.force, save_to_parsed_tables=body.save_to_parsed_tables
    )
    return _to_response(result)
