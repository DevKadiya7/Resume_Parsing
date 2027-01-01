"""Embedding caches: never pay twice for the same text, model and size.

Two layers, both keyed by `(sha256 of the exact text, model, dimension)`:

* persistent - vectors already stored in `embedding_chunks` (any resume) are
  reused when the same chunk text appears again, e.g. after a re-upload, a
  force-regeneration, or boilerplate shared between resumes;
* in-process LRU - job descriptions and search queries, which have no table.

A different model or dimension is a different key, so changing
`OPENAI_EMBEDDING_MODEL` can never serve a vector from the old model.
"""

import threading
from collections import OrderedDict

from app.repositories.embedding_chunk_repository import EmbeddingChunkRepository

CacheKey = tuple[str, str, int]


class QueryEmbeddingCache:
    """Small thread-safe LRU for transient embeddings (queries, job descriptions)."""

    def __init__(self, max_entries: int) -> None:
        self._max = max_entries
        self._data: OrderedDict[CacheKey, list[float]] = OrderedDict()
        self._lock = threading.Lock()

    def get(self, key: CacheKey) -> list[float] | None:
        with self._lock:
            value = self._data.get(key)
            if value is not None:
                self._data.move_to_end(key)
            return value

    def put(self, key: CacheKey, vector: list[float]) -> None:
        if self._max <= 0:
            return
        with self._lock:
            self._data[key] = vector
            self._data.move_to_end(key)
            while len(self._data) > self._max:
                self._data.popitem(last=False)

    def clear(self) -> None:
        with self._lock:
            self._data.clear()

    def __len__(self) -> int:
        return len(self._data)


class EmbeddingCacheService:
    """Looks vectors up in the persistent store and the transient LRU."""

    def __init__(self, repository: EmbeddingChunkRepository, query_cache: QueryEmbeddingCache):
        self._repository = repository
        self._query_cache = query_cache

    async def get_stored(
        self, content_hashes: list[str], *, model: str, dimension: int
    ) -> dict[str, list[float]]:
        """Stored vectors for already-embedded texts, by content hash."""
        return await self._repository.find_cached_vectors(
            content_hashes, model=model, dimension=dimension
        )

    def get_query(self, content_hash: str, *, model: str, dimension: int) -> list[float] | None:
        return self._query_cache.get((content_hash, model, dimension))

    def put_query(
        self, content_hash: str, vector: list[float], *, model: str, dimension: int
    ) -> None:
        self._query_cache.put((content_hash, model, dimension), vector)
