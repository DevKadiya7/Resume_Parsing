"""Request/response models for the RAG endpoints (Phase 4)."""

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.chunking_service import Section


class RagRetrieveRequest(BaseModel):
    """Question plus retrieval controls. Unset numeric fields use server defaults."""

    model_config = ConfigDict(extra="forbid")

    # Upper length bound is enforced against RAG_MAX_QUESTION_CHARS in the service.
    question: str = Field(min_length=1, max_length=8000)
    # Scopes retrieval to these resumes. This is a filter, NOT authorization:
    # there is no authentication yet, so anyone can name any resume id.
    resume_ids: list[uuid.UUID] | None = Field(default=None, max_length=500)
    sections: list[Section] | None = Field(default=None, max_length=len(Section))
    top_k: int | None = Field(default=None, ge=1, le=20)
    min_score: float | None = Field(default=None, ge=-1.0, le=1.0)
    max_context_chars: int | None = Field(default=None, ge=200, le=24000)

    @field_validator("question")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("question must not be blank")
        return value.strip()


class RagAskRequest(RagRetrieveRequest):
    pass


class RagSource(BaseModel):
    """A retrieved chunk, identified so an answer can be traced to resume text."""

    source_id: int
    resume_id: uuid.UUID
    chunk_id: uuid.UUID
    chunk_index: int
    section: str
    score: float


class RagContextChunk(RagSource):
    text: str


class RagRetrieval(BaseModel):
    retrieved_count: int
    context_chars: int
    # True when at least one retrieved chunk did not fit the context budget.
    context_truncated: bool
    # Requested resume ids with no stored embeddings for the current model. Unknown
    # ids and not-yet-embedded resumes are deliberately indistinguishable.
    resume_ids_without_embeddings: list[uuid.UUID] = Field(default_factory=list)
    embedding_model: str


class RagRetrieveResponse(RagRetrieval):
    query_cached: bool
    chunks: list[RagContextChunk]


class RagAskResponse(RagRetrieval):
    # answered: grounded answer with citations.
    # insufficient_context: chunks were retrieved but the model found no answer in them.
    # no_context: nothing scored above the threshold; the chat model was not called.
    status: Literal["answered", "insufficient_context", "no_context"]
    answer: str | None
    sources: list[RagSource]
    chat_model: str | None
    prompt_version: str
