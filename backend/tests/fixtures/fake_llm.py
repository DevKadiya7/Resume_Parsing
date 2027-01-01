"""A scripted `LLMProvider` for tests — no network, no paid calls.

Later phases (extraction, RAG, chat) reuse this: queue the JSON strings the
"model" should return, and inspect `calls` to assert what was sent.
"""

from app.services.llm.llm_service import LLMProvider


class FakeLLMProvider(LLMProvider):
    def __init__(
        self,
        responses: list[str | Exception] | None = None,
        *,
        embeddings: dict[str, list[float]] | None = None,
        dimensions: int = 4,
        model: str = "fake-chat-model",
        embedding_model: str = "fake-embedding-model",
        embed_errors: list[Exception | None] | None = None,
    ) -> None:
        self._embedding_model = embedding_model
        # One entry consumed per embed() call: an Exception is raised, None
        # lets the call succeed. Lets tests fail the Nth batch.
        self._embed_errors = list(embed_errors or [])
        self._model = model
        self._responses = list(responses or [])
        self._embeddings = embeddings or {}
        self._dimensions = dimensions
        self.calls: list[tuple[str, str]] = []
        self.embed_calls: list[list[str]] = []

    @property
    def model(self) -> str:
        return self._model

    @property
    def embedding_model(self) -> str:
        return self._embedding_model

    async def chat_json(self, system: str, user: str) -> str:
        self.calls.append((system, user))
        if not self._responses:
            raise AssertionError("FakeLLMProvider has no scripted response left")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.embed_calls.append(list(texts))
        if self._embed_errors:
            error = self._embed_errors.pop(0)
            if error is not None:
                raise error
        return [self._embeddings.get(t, self._hash_vector(t)) for t in texts]

    def _hash_vector(self, text: str) -> list[float]:
        # Deterministic, text-dependent, fixed-dimension — enough for caching tests.
        seed = sum(ord(c) for c in text) or 1
        return [float((seed * (i + 1)) % 7 + 1) for i in range(self._dimensions)]
