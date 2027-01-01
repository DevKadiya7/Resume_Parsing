"""Request/response models for the embedding endpoints."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.services.chunking_service import Section

MAX_QUERY_CHARS = 8000
MAX_JOB_DESCRIPTION_CHARS = 20000
MAX_SEARCH_RESUME_IDS = 100


class GenerateResumeEmbeddingsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Regenerate even if stored embeddings are already current.
    force: bool = False


class ResumeEmbeddingResponse(BaseModel):
    resume_id: uuid.UUID
    status: str  # "generated" | "reused"
    reused: bool
    chunk_count: int
    embedding_model: str
    embedding_dimension: int
    chunking_version: str
    sections: dict[str, int]
    # Provider calls avoided because the same text was already embedded.
    chunks_from_cache: int = 0
    chunks_embedded: int = 0
    duplicate_chunks_dropped: int = 0


class JobEmbeddingRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    description: str = Field(min_length=1, max_length=MAX_JOB_DESCRIPTION_CHARS)
    include_vector: bool = False

    @field_validator("description")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("description must not be blank")
        return value


class JobEmbeddingResponse(BaseModel):
    content_hash: str
    embedding_model: str
    embedding_dimension: int
    cached: bool
    embedding: list[float] | None = None


class EmbeddingStatusResponse(BaseModel):
    resume_id: uuid.UUID
    # "not_generated" | "ready" | "stale"
    status: str
    chunk_count: int = 0
    embedding_model: str | None = None
    embedding_dimension: int | None = None
    chunking_version: str | None = None
    sections: dict[str, int] = Field(default_factory=dict)
    # Why stored embeddings no longer match the current configuration.
    stale_reasons: list[str] = Field(default_factory=list)
    last_generated_at: datetime | None = None


class EmbeddingSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(min_length=1, max_length=MAX_QUERY_CHARS)
    top_k: int = Field(default=5, ge=1, le=50)
    resume_ids: list[uuid.UUID] | None = Field(default=None, max_length=MAX_SEARCH_RESUME_IDS)
    sections: list[Section] | None = Field(default=None, max_length=len(Section))
    min_score: float | None = Field(default=None, ge=-1.0, le=1.0)

    @field_validator("query")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("query must not be blank")
        return value


class EmbeddingSearchHit(BaseModel):
    chunk_id: uuid.UUID
    resume_id: uuid.UUID
    chunk_index: int
    section: str
    text: str
    score: float
    metadata: dict[str, Any]


class EmbeddingSearchResponse(BaseModel):
    query_cached: bool
    embedding_model: str
    results: list[EmbeddingSearchHit]
