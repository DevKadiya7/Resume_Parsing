"""LLM-based structured resume extraction, with a regex fallback and reuse.

Flow
----
    PDF -> cleaned text (cached on the resume) -> [reuse an identical stored
    result?] -> LLM -> Pydantic validation -> grounding filter -> store a new
    version.   On any LLM failure -> regex `ParserService` -> store (degraded).

Guarantees
----------
* The resume's PDF and cached text are never modified.
* Output from the model is validated (shape) and grounded (claims checked
  against the resume text) before it is stored or returned.
* Identical work is not repeated: a stored result is reused when the source
  text, method, model, prompt/parser version and schema version all match.
* With `LLM_ENABLED=false` (the default) no network call is made; the regex
  parser produces the result and it is stored like any other version.
* Concurrent identical requests for one resume are serialised in-process so
  only the first does the work (multi-process deployments can still race to
  a harmless duplicate version — see `docs/LLM_RAG_ARCHITECTURE.md`).
"""

import asyncio
import hashlib
import uuid
import weakref
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from app.core.logger import get_logger
from app.exceptions.custom_exceptions import ResumeNotFoundException, StorageException
from app.models.resume import Resume
from app.models.resume_extraction import (
    ExtractionMethod,
    ExtractionStatus,
    FallbackReason,
    ResumeExtraction,
)
from app.repositories.parsed_resume_repository import ParsedResumeRepository
from app.repositories.resume_extraction_repository import ResumeExtractionRepository
from app.repositories.resume_repository import ResumeRepository
from app.schemas.llm_extraction import (
    EXTRACTION_SCHEMA_VERSION,
    LLMResumeExtraction,
    from_parsed_resume_data,
    to_parsed_resume_data,
)
from app.schemas.parsed_resume import ParsedResumeData
from app.services.extractors import text_extractor
from app.services.llm.grounding import ground_extraction
from app.services.llm.llm_exceptions import (
    LLMError,
    LLMInvalidResponseError,
    LLMNotConfiguredError,
    LLMProviderError,
    LLMTimeoutError,
)
from app.services.llm.llm_service import LLMService
from app.services.llm.prompt_templates import (
    RESUME_EXTRACTION_PROMPT_VERSION,
    build_resume_extraction_system_prompt,
)
from app.services.parser_service import ParserService
from app.services.resume_text_cache import get_or_extract_text

logger = get_logger(__name__)

# Recorded on regex rows; bump when the regex parser's behaviour changes
# materially so old regex results stop being reused.
REGEX_PARSER_VERSION = "regex-parser-v1"

# One lock per resume id, held only while that resume is being extracted.
_locks: "weakref.WeakValueDictionary[uuid.UUID, asyncio.Lock]" = weakref.WeakValueDictionary()


def _lock_for(resume_id: uuid.UUID) -> asyncio.Lock:
    lock = _locks.get(resume_id)
    if lock is None:
        lock = asyncio.Lock()
        _locks[resume_id] = lock
    return lock


@dataclass
class ExtractionResult:
    """A stored extraction plus what the caller needs to render it."""

    record: ResumeExtraction
    data: LLMResumeExtraction
    parsed: ParsedResumeData
    reused: bool
    saved_to_parsed_tables: bool = False
    parsed_tables_skipped_reason: str | None = None


def _fallback_reason(exc: LLMError) -> FallbackReason:
    if isinstance(exc, LLMNotConfiguredError):
        return FallbackReason.LLM_NOT_CONFIGURED
    if isinstance(exc, LLMTimeoutError):
        return FallbackReason.LLM_TIMEOUT
    if isinstance(exc, LLMInvalidResponseError):
        return FallbackReason.LLM_INVALID_RESPONSE
    if isinstance(exc, LLMProviderError):
        return FallbackReason.LLM_PROVIDER_ERROR
    return FallbackReason.LLM_ERROR


class ExtractionService:
    """Coordinates extraction, fallback, versioning and reuse for one resume."""

    def __init__(
        self,
        *,
        resume_repository: ResumeRepository,
        extraction_repository: ResumeExtractionRepository,
        parsed_resume_repository: ParsedResumeRepository,
        parser_service: ParserService,
        llm_service: LLMService,
    ) -> None:
        self._resumes = resume_repository
        self._extractions = extraction_repository
        self._parsed = parsed_resume_repository
        self._parser = parser_service
        self._llm = llm_service

    async def extract(
        self,
        resume_id: uuid.UUID,
        *,
        force: bool = False,
        save_to_parsed_tables: bool = False,
    ) -> ExtractionResult:
        resume = await self._resumes.get_by_id(resume_id)
        if resume is None:
            raise ResumeNotFoundException("Resume not found.")

        async with _lock_for(resume_id):
            result = await self._extract_locked(resume, force=force)

        if save_to_parsed_tables:
            await self._maybe_save_parsed(result)
        return result

    # ------------------------------------------------------------------

    async def _extract_locked(self, resume: Resume, *, force: bool) -> ExtractionResult:
        # Preserves the original: the cleaned text is cached on the resume row
        # and the PDF is left untouched. A corrupted/encrypted/empty PDF raises
        # the same 422s the existing parser does — the LLM cannot help there.
        text = await get_or_extract_text(resume, self._resumes)
        content_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()

        use_llm = self._llm.enabled
        method = ExtractionMethod.LLM if use_llm else ExtractionMethod.REGEX
        model_name = self._llm.model if use_llm else None
        pipeline_version = RESUME_EXTRACTION_PROMPT_VERSION if use_llm else REGEX_PARSER_VERSION

        if not force:
            reused = await self._try_reuse(
                resume.id, content_hash, method, model_name, pipeline_version
            )
            if reused is not None:
                logger.info(
                    "Extraction reused: resume_id=%s version=%d method=%s",
                    resume.id,
                    reused.record.version,
                    method.value,
                )
                return reused

        pdf_bytes = await self._read_pdf(resume)
        fallback: FallbackReason | None = None
        dropped = 0
        truncated = False

        data: LLMResumeExtraction | None = None
        parsed: ParsedResumeData | None = None

        if use_llm:
            try:
                data, dropped, truncated = await self._extract_with_llm(text, pdf_bytes)
            except LLMError as exc:
                fallback = _fallback_reason(exc)
                logger.warning(
                    "LLM extraction failed, using regex fallback: resume_id=%s reason=%s",
                    resume.id,
                    fallback.value,
                )

        if data is None:
            # Intentional regex (LLM off) or fallback after an LLM failure.
            parsed = await asyncio.to_thread(self._parser.parse, pdf_bytes)
            data = from_parsed_resume_data(parsed)
            method = ExtractionMethod.REGEX
            model_name = None
            pipeline_version = REGEX_PARSER_VERSION
            dropped = 0
            truncated = False

        status = ExtractionStatus.DEGRADED if fallback else ExtractionStatus.COMPLETED
        record = await self._extractions.create_next_version(
            resume.id,
            extraction_method=method.value,
            status=status.value,
            fallback_reason=fallback.value if fallback else None,
            model_name=model_name,
            pipeline_version=pipeline_version,
            schema_version=EXTRACTION_SCHEMA_VERSION,
            content_hash=content_hash,
            source_chars=len(text),
            truncated=truncated,
            ungrounded_dropped=dropped,
            extracted_data=data.model_dump(mode="json"),
        )
        logger.info(
            "Extraction stored: resume_id=%s version=%d method=%s status=%s dropped=%d",
            resume.id,
            record.version,
            method.value,
            status.value,
            dropped,
        )
        return ExtractionResult(
            record=record,
            data=data,
            parsed=parsed if parsed is not None else to_parsed_resume_data(data),
            reused=False,
        )

    async def _extract_with_llm(
        self, text: str, pdf_bytes: bytes
    ) -> tuple[LLMResumeExtraction, int, bool]:
        # Real LinkedIn/GitHub links are often hyperlink annotations whose URL
        # never appears in the visible text; give the model (and the grounding
        # check) the same view the regex path gets.
        links = await asyncio.to_thread(text_extractor.extract_hyperlink_uris, pdf_bytes)
        source_text = text
        if links:
            source_text = f"{text}\n\nLinks embedded in the document:\n" + "\n".join(links)

        truncated = len(source_text) > self._llm.max_input_chars
        extraction = await self._llm.complete_structured(
            system=build_resume_extraction_system_prompt(),
            untrusted_text=source_text,
            schema=LLMResumeExtraction,
        )
        grounded, report = ground_extraction(extraction, source_text)
        if report.total:
            logger.info("Grounding discarded unsupported items: %s", dict(report.dropped))
        return grounded, report.total, truncated

    async def _try_reuse(
        self,
        resume_id: uuid.UUID,
        content_hash: str,
        method: ExtractionMethod,
        model_name: str | None,
        pipeline_version: str,
    ) -> ExtractionResult | None:
        record = await self._extractions.find_reusable(
            resume_id=resume_id,
            content_hash=content_hash,
            extraction_method=method.value,
            model_name=model_name,
            pipeline_version=pipeline_version,
            schema_version=EXTRACTION_SCHEMA_VERSION,
        )
        if record is None:
            return None
        try:
            data = LLMResumeExtraction.model_validate(record.extracted_data)
        except ValidationError:
            # A stored row we can no longer read is not a cache hit.
            logger.warning(
                "Stored extraction unreadable, recomputing: resume_id=%s version=%d",
                resume_id,
                record.version,
            )
            return None
        return ExtractionResult(
            record=record, data=data, parsed=to_parsed_resume_data(data), reused=True
        )

    async def _maybe_save_parsed(self, result: ExtractionResult) -> None:
        resume_id = result.record.resume_id
        if await self._parsed.exists_for_resume(resume_id):
            result.parsed_tables_skipped_reason = "already_parsed"
            return
        await self._parsed.save_parsed_data(resume_id, result.parsed)
        result.saved_to_parsed_tables = True

    @staticmethod
    async def _read_pdf(resume: Resume) -> bytes:
        try:
            return await asyncio.to_thread(Path(resume.storage_path).read_bytes)
        except OSError as exc:
            logger.exception("Stored resume file missing on disk: resume_id=%s", resume.id)
            raise StorageException("The stored resume file could not be read from disk.") from exc
