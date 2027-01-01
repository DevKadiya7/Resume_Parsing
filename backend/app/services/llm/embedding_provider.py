"""Embedding provider: turns texts into validated vectors.

Wraps the Phase 1 `LLMService`, so it inherits the provider's timeouts,
retry-with-backoff and disabled/not-configured handling, and adds what only
the embedding use case needs: batching with a limit, and refusing any vector
the database could not store or compare (wrong length, NaN/inf, wrong count).
A failure raises before the caller has written anything.
"""

import math
from abc import ABC, abstractmethod

from app.core.logger import get_logger
from app.services.llm.llm_exceptions import EmbeddingDimensionError, EmbeddingError
from app.services.llm.llm_service import LLMService

logger = get_logger(__name__)


class EmbeddingProvider(ABC):
    """Anything that can embed text into fixed-size vectors."""

    @property
    @abstractmethod
    def model(self) -> str:
        """Embedding model identifier, stored with every vector."""

    @property
    @abstractmethod
    def dimensions(self) -> int:
        """Required vector length."""

    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]:
        """One validated vector per text, in input order."""


class LLMEmbeddingProvider(EmbeddingProvider):
    def __init__(self, llm_service: LLMService, *, dimensions: int, batch_size: int) -> None:
        if batch_size < 1:
            raise ValueError("batch_size must be >= 1")
        self._llm = llm_service
        self._dimensions = dimensions
        self._batch_size = batch_size

    @property
    def model(self) -> str:
        return self._llm.embedding_model

    @property
    def dimensions(self) -> int:
        return self._dimensions

    @property
    def enabled(self) -> bool:
        return self._llm.enabled

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), self._batch_size):
            batch = texts[start : start + self._batch_size]
            result = await self._llm.embed(batch)
            self._validate(result, expected=len(batch))
            vectors.extend(result)
        logger.info(
            "Embedded texts: model=%s count=%d batches=%d",
            self.model,
            len(texts),
            -(-len(texts) // self._batch_size),
        )
        return vectors

    def _validate(self, vectors: list[list[float]], *, expected: int) -> None:
        if len(vectors) != expected:
            raise EmbeddingError("The AI service returned the wrong number of embeddings.")
        for vector in vectors:
            if len(vector) != self._dimensions:
                # Lengths only - never the vector or the text it came from.
                logger.error(
                    "Embedding dimension mismatch: expected=%d got=%d model=%s",
                    self._dimensions,
                    len(vector),
                    self.model,
                )
                raise EmbeddingDimensionError(
                    "The AI service returned embeddings of an unexpected size."
                )
            if not all(math.isfinite(x) for x in vector):
                raise EmbeddingError("The AI service returned an invalid embedding.")
