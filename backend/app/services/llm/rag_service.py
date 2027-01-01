"""Retrieval-augmented answers over stored resume chunks.

    question -> embed (cached) -> pgvector cosine search (top-k, threshold,
    resume/section filters) -> context within a character budget
    -> [nothing relevant: stop, no chat call] -> chat model, sources only
    -> validate JSON and citations -> answer + source references

What this does NOT do
---------------------
* No authentication or authorization (Phase 7). `resume_ids` narrows a search;
  it does not stop anyone from naming another resume's id. Searching all resumes
  is refused unless `RAG_ALLOW_UNSCOPED_QUERIES` is set.
* Retrieved chunks are untrusted text. Delimiters and a data-only system prompt
  raise the bar, but they cannot make injection impossible. What bounds harm is
  structural: the model has no tools, it cannot change what is retrieved or who
  may see it, and its output must validate and may only cite sources that were
  actually sent. An answer that does not is rejected, never returned.
* Nothing from a question, a resume or an answer is logged - only ids, sizes,
  counts and timings.
"""

import time
import uuid
from dataclasses import dataclass, field

from fastapi import status
from pydantic import BaseModel, Field, field_validator

from app.core.logger import get_logger
from app.exceptions.custom_exceptions import AppException
from app.models.embedding_chunk import EmbeddingChunk
from app.repositories.embedding_chunk_repository import EmbeddingChunkRepository
from app.services.llm.embedding_service import EmbeddingService
from app.services.llm.llm_exceptions import LLMInvalidResponseError, RagScopeRequiredError
from app.services.llm.llm_service import LLMService
from app.services.llm.prompt_templates import (
    RAG_ANSWER_PROMPT_VERSION,
    build_rag_system_prompt,
    build_rag_user_message,
)

logger = get_logger(__name__)

# Characters reserved for the system prompt, question and block markup when
# sizing the context against the LLM's own input cap.
_PROMPT_OVERHEAD_CHARS = 2500


class RagLLMAnswer(BaseModel):
    """The only shape accepted from the chat model."""

    answerable: bool
    answer: str | None = None
    used_sources: list[int] = Field(default_factory=list)

    @field_validator("used_sources")
    @classmethod
    def _plain_ints(cls, value: list[int]) -> list[int]:
        if len(value) > 100:
            raise ValueError("too many sources")
        return value


@dataclass(frozen=True)
class ContextChunk:
    source_id: int
    chunk: EmbeddingChunk
    score: float


@dataclass
class RetrievalResult:
    chunks: list[ContextChunk]
    retrieved_count: int
    context_chars: int
    truncated: bool
    without_embeddings: list[uuid.UUID]
    embedding_model: str
    query_cached: bool = False


@dataclass
class AskResult:
    status: str  # answered | insufficient_context | no_context
    answer: str | None
    sources: list[ContextChunk]
    retrieval: RetrievalResult
    chat_model: str | None
    prompt_version: str = RAG_ANSWER_PROMPT_VERSION
    cited_ids: list[int] = field(default_factory=list)


class RagService:
    def __init__(
        self,
        *,
        embedding_service: EmbeddingService,
        chunk_repository: EmbeddingChunkRepository,
        llm_service: LLMService,
        top_k: int,
        min_score: float,
        max_context_chars: int,
        max_question_chars: int,
        max_resume_ids: int,
        max_answer_chars: int,
        allow_unscoped: bool,
    ) -> None:
        self._embeddings = embedding_service
        self._chunks = chunk_repository
        self._llm = llm_service
        self._top_k = top_k
        self._min_score = min_score
        self._max_context = max_context_chars
        self._max_question = max_question_chars
        self._max_resume_ids = max_resume_ids
        self._max_answer = max_answer_chars
        self._allow_unscoped = allow_unscoped

    # -- retrieval ----------------------------------------------------------

    def _validate_request(self, question: str, resume_ids: list[uuid.UUID] | None) -> None:
        if len(question) > self._max_question:
            raise RagQuestionTooLong(self._max_question)
        if resume_ids is not None and len(resume_ids) > self._max_resume_ids:
            raise RagScopeRequiredError(
                f"At most {self._max_resume_ids} resume_ids may be given per question."
            )
        if not resume_ids and not self._allow_unscoped:
            raise RagScopeRequiredError(
                "resume_ids is required: questions across all resumes are disabled."
            )

    def _budget(self, requested: int | None) -> int:
        limit = min(
            self._max_context, max(500, self._llm.max_input_chars - _PROMPT_OVERHEAD_CHARS)
        )
        return min(requested, limit) if requested else limit

    async def retrieve(
        self,
        question: str,
        *,
        resume_ids: list[uuid.UUID] | None = None,
        sections: list[str] | None = None,
        top_k: int | None = None,
        min_score: float | None = None,
        max_context_chars: int | None = None,
    ) -> RetrievalResult:
        unique_ids = list(dict.fromkeys(resume_ids)) if resume_ids else None
        self._validate_request(question, unique_ids)
        budget = self._budget(max_context_chars)

        search = await self._embeddings.search(
            question,
            top_k=top_k or self._top_k,
            resume_ids=unique_ids,
            sections=sections,
            min_score=self._min_score if min_score is None else min_score,
        )

        selected: list[ContextChunk] = []
        seen: set[uuid.UUID] = set()
        used = 0
        truncated = False
        for hit in search.hits:
            chunk = hit.chunk
            if chunk.id in seen:
                continue
            size = len(chunk.chunk_text)
            if used + size > budget:
                # Whole chunks only: skip this one, a smaller lower-ranked chunk may fit.
                truncated = True
                continue
            seen.add(chunk.id)
            used += size
            selected.append(ContextChunk(len(selected) + 1, chunk, hit.score))

        without: list[uuid.UUID] = []
        if unique_ids:
            present = await self._chunks.resume_ids_with_chunks(
                unique_ids,
                model=self._embeddings.provider.model,
                dimension=self._embeddings.provider.dimensions,
            )
            without = [rid for rid in unique_ids if rid not in present]

        logger.info(
            "RAG retrieval: hits=%d used=%d chars=%d truncated=%s scoped=%s",
            len(search.hits),
            len(selected),
            used,
            truncated,
            unique_ids is not None,
        )
        return RetrievalResult(
            chunks=selected,
            retrieved_count=len(search.hits),
            context_chars=used,
            truncated=truncated,
            without_embeddings=without,
            embedding_model=search.model,
            query_cached=search.query_cached,
        )

    # -- answering ----------------------------------------------------------

    async def ask(
        self,
        question: str,
        *,
        resume_ids: list[uuid.UUID] | None = None,
        sections: list[str] | None = None,
        top_k: int | None = None,
        min_score: float | None = None,
        max_context_chars: int | None = None,
    ) -> AskResult:
        retrieval = await self.retrieve(
            question,
            resume_ids=resume_ids,
            sections=sections,
            top_k=top_k,
            min_score=min_score,
            max_context_chars=max_context_chars,
        )
        if not retrieval.chunks:
            return AskResult("no_context", None, [], retrieval, chat_model=None)

        user = build_rag_user_message(
            question,
            [(c.source_id, c.chunk.section, c.chunk.chunk_text) for c in retrieval.chunks],
        )
        started = time.perf_counter()
        llm_answer = await self._llm.complete_structured_messages(
            system=build_rag_system_prompt(), user=user, schema=RagLLMAnswer
        )
        elapsed_ms = int((time.perf_counter() - started) * 1000)

        if not llm_answer.answerable:
            logger.info("RAG answer: status=insufficient_context ms=%d", elapsed_ms)
            return AskResult(
                "insufficient_context", None, [], retrieval, chat_model=self._llm.model
            )

        answer = (llm_answer.answer or "").strip()
        if not answer or len(answer) > self._max_answer:
            raise LLMInvalidResponseError("The AI service response was unusable.")
        by_id = {c.source_id: c for c in retrieval.chunks}
        cited = list(dict.fromkeys(llm_answer.used_sources))
        if not cited or any(source_id not in by_id for source_id in cited):
            # An answer with no citations, or citing a source that was never sent,
            # is ungrounded by definition: refuse it rather than return it.
            logger.warning("RAG answer rejected: invalid citations (count=%d)", len(cited))
            raise LLMInvalidResponseError("The AI service response could not be verified.")

        logger.info("RAG answer: status=answered cited=%d ms=%d", len(cited), elapsed_ms)
        return AskResult(
            "answered",
            answer,
            [by_id[source_id] for source_id in sorted(cited)],
            retrieval,
            chat_model=self._llm.model,
            cited_ids=sorted(cited),
        )


class RagQuestionTooLong(AppException):
    """Question longer than RAG_MAX_QUESTION_CHARS (422)."""

    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY

    def __init__(self, limit: int) -> None:
        super().__init__(f"The question is too long (maximum {limit} characters).")
