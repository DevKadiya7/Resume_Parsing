"""Provider-agnostic LLM access: chat-to-validated-JSON and embeddings.

Layers
------
* `LLMProvider` — the narrow interface a backend must implement (one chat-JSON
  call, one batch-embedding call). Swapping vendors means writing another
  subclass; nothing above this file knows about OpenAI.
* `OpenAIProvider` — talks to an OpenAI-compatible REST API with `httpx`
  (already a project dependency; no SDK). Owns timeouts and retry/backoff.
* `LLMService` — what the rest of the app uses. Enforces `LLM_ENABLED`,
  wraps untrusted text, and **validates every response against a Pydantic
  model**; raw model output never leaves this module.

Logging records the operation, model, attempt, status code, latency and
token counts. It never records prompts, completions, resume text or keys.
"""

import asyncio
import json
import random
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, SecretStr, ValidationError

from app.core.config import Settings
from app.core.logger import get_logger
from app.services.llm.llm_exceptions import (
    LLMDisabledError,
    LLMInvalidResponseError,
    LLMNotConfiguredError,
    LLMProviderError,
    LLMTimeoutError,
)
from app.services.llm.prompt_templates import wrap_untrusted

logger = get_logger(__name__)

T = TypeVar("T", bound=BaseModel)

_RETRYABLE_STATUS = frozenset({408, 409, 429, 500, 502, 503, 504})
_MAX_RETRY_AFTER_SECONDS = 30.0
_MAX_EMBED_BATCH = 256


class LLMProvider(ABC):
    """What a concrete LLM backend must provide."""

    @property
    @abstractmethod
    def model(self) -> str:
        """Chat model identifier (recorded alongside extraction results)."""

    @property
    @abstractmethod
    def embedding_model(self) -> str:
        """Embedding model identifier (recorded alongside stored vectors)."""

    @abstractmethod
    async def chat_json(self, system: str, user: str) -> str:
        """Run one chat completion in JSON mode and return the raw message text."""

    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Return one embedding vector per input text, in input order."""

    async def aclose(self) -> None:  # noqa: B027 - optional hook
        """Release network resources. Default: nothing to release."""


class OpenAIProvider(LLMProvider):
    """OpenAI-compatible REST provider with timeouts and exponential backoff."""

    def __init__(
        self,
        *,
        api_key: SecretStr | None,
        model: str,
        embedding_model: str,
        base_url: str,
        timeout_seconds: float,
        max_retries: int,
        retry_base_delay_seconds: float,
        client: httpx.AsyncClient | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._embedding_model = embedding_model
        self._base_url = base_url.rstrip("/")
        self._timeout = timeout_seconds
        self._max_retries = max_retries
        self._base_delay = retry_base_delay_seconds
        self._client = client
        self._owns_client = client is None
        self._sleep = sleep

    @property
    def model(self) -> str:
        return self._model

    @property
    def embedding_model(self) -> str:
        return self._embedding_model

    async def aclose(self) -> None:
        if self._client is not None and self._owns_client:
            await self._client.aclose()
            self._client = None

    async def chat_json(self, system: str, user: str) -> str:
        payload = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {"type": "json_object"},
            # Extraction/analysis, not creative writing: keep it repeatable.
            "temperature": 0,
        }
        body = await self._post("chat", "/chat/completions", payload)
        try:
            choice = body["choices"][0]
            content = choice["message"]["content"]
            finish_reason = choice.get("finish_reason")
        except (KeyError, IndexError, TypeError) as exc:
            raise LLMInvalidResponseError(
                "The AI service returned an unexpected response."
            ) from exc
        if finish_reason == "length":
            # A cut-off completion is truncated JSON at best; do not guess.
            raise LLMInvalidResponseError("The AI service response was incomplete.")
        if not isinstance(content, str) or not content.strip():
            raise LLMInvalidResponseError("The AI service returned an empty response.")
        return content

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        vectors: list[list[float]] = []
        for start in range(0, len(texts), _MAX_EMBED_BATCH):
            batch = texts[start : start + _MAX_EMBED_BATCH]
            body = await self._post(
                "embed",
                "/embeddings",
                {"model": self._embedding_model, "input": batch},
            )
            vectors.extend(self._parse_embeddings(body, expected=len(batch)))
        dimensions = {len(vector) for vector in vectors}
        if len(dimensions) != 1:
            raise LLMInvalidResponseError("The AI service returned inconsistent embeddings.")
        return vectors

    @staticmethod
    def _parse_embeddings(body: dict[str, Any], *, expected: int) -> list[list[float]]:
        try:
            items = sorted(body["data"], key=lambda item: item["index"])
            vectors = [[float(x) for x in item["embedding"]] for item in items]
        except (KeyError, TypeError, ValueError) as exc:
            raise LLMInvalidResponseError(
                "The AI service returned an unexpected response."
            ) from exc
        if len(vectors) != expected or any(len(vector) == 0 for vector in vectors):
            raise LLMInvalidResponseError("The AI service returned an unexpected response.")
        return vectors

    # -- transport -------------------------------------------------------

    def _get_client(self) -> httpx.AsyncClient:
        if self._client is None:
            self._client = httpx.AsyncClient(timeout=self._timeout)
        return self._client

    def _retry_delay(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                return min(max(float(retry_after), 0.0), _MAX_RETRY_AFTER_SECONDS)
            except ValueError:
                pass  # HTTP-date form: ignore and use our own backoff.
        delay = self._base_delay * (2**attempt)
        return delay + random.uniform(0, delay * 0.25)  # noqa: S311 - jitter, not security

    async def _post(self, operation: str, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self._api_key is None or not self._api_key.get_secret_value():
            raise LLMNotConfiguredError("The AI service is not configured.")

        headers = {
            "Authorization": f"Bearer {self._api_key.get_secret_value()}",
            "Content-Type": "application/json",
        }
        url = f"{self._base_url}{path}"
        client = self._get_client()
        attempts = self._max_retries + 1
        last_timeout = False

        for attempt in range(attempts):
            started = time.monotonic()
            retry_after: str | None = None
            try:
                response = await client.post(
                    url, json=payload, headers=headers, timeout=self._timeout
                )
            except httpx.TimeoutException:
                last_timeout = True
                logger.warning(
                    "LLM %s timed out: model=%s attempt=%d/%d",
                    operation,
                    self._model,
                    attempt + 1,
                    attempts,
                )
            except httpx.TransportError as exc:
                last_timeout = False
                logger.warning(
                    "LLM %s transport error: %s attempt=%d/%d",
                    operation,
                    type(exc).__name__,
                    attempt + 1,
                    attempts,
                )
            else:
                last_timeout = False
                elapsed_ms = (time.monotonic() - started) * 1000
                if response.status_code == 200:
                    return self._decode_success(operation, response, elapsed_ms)
                logger.warning(
                    "LLM %s HTTP %d: model=%s attempt=%d/%d latency_ms=%.0f",
                    operation,
                    response.status_code,
                    self._model,
                    attempt + 1,
                    attempts,
                    elapsed_ms,
                )
                if response.status_code not in _RETRYABLE_STATUS:
                    # 400/401/403/404/422...: retrying cannot help, and echoing the
                    # upstream body could leak prompt or account details.
                    raise LLMProviderError("The AI service rejected the request.", retryable=False)
                retry_after = response.headers.get("retry-after")

            if attempt < attempts - 1:
                await self._sleep(self._retry_delay(attempt, retry_after))

        if last_timeout:
            raise LLMTimeoutError("The AI service timed out.")
        raise LLMProviderError("The AI service is temporarily unavailable.", retryable=True)

    @staticmethod
    def _decode_success(
        operation: str, response: httpx.Response, elapsed_ms: float
    ) -> dict[str, Any]:
        try:
            body = response.json()
        except ValueError as exc:
            raise LLMInvalidResponseError(
                "The AI service returned an unexpected response."
            ) from exc
        if not isinstance(body, dict):
            raise LLMInvalidResponseError("The AI service returned an unexpected response.")
        raw_usage = body.get("usage")
        usage: dict[str, Any] = raw_usage if isinstance(raw_usage, dict) else {}
        logger.info(
            "LLM %s ok: latency_ms=%.0f prompt_tokens=%s total_tokens=%s",
            operation,
            elapsed_ms,
            usage.get("prompt_tokens"),
            usage.get("total_tokens"),
        )
        return body


class LLMService:
    """The application-facing LLM entry point."""

    def __init__(self, provider: LLMProvider, *, enabled: bool, max_input_chars: int) -> None:
        self._provider = provider
        self._enabled = enabled
        self._max_input_chars = max_input_chars

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def max_input_chars(self) -> int:
        return self._max_input_chars

    @property
    def model(self) -> str:
        return self._provider.model

    @property
    def embedding_model(self) -> str:
        return self._provider.embedding_model

    def _require_enabled(self) -> None:
        if not self._enabled:
            raise LLMDisabledError("AI features are disabled.")

    async def complete_structured(self, *, system: str, untrusted_text: str, schema: type[T]) -> T:
        """Ask the model about `untrusted_text` and return a validated `schema` instance.

        Raises `LLMInvalidResponseError` if the output is not JSON or does not
        satisfy `schema` — callers fall back instead of consuming bad data.
        """
        self._require_enabled()
        user = wrap_untrusted(untrusted_text, max_chars=self._max_input_chars)
        raw = await self._provider.chat_json(system, user)
        return self.parse_structured(raw, schema)

    async def complete_structured_messages(self, *, system: str, user: str, schema: type[T]) -> T:
        """Like `complete_structured`, but the caller supplies the finished user message.

        For prompts that mix trusted instructions with several untrusted pieces
        (e.g. a question plus numbered retrieved sources): the caller is
        responsible for delimiting untrusted text (see `prompt_templates`) and
        for keeping `user` within its own size budget. Output handling is the
        same: JSON only, validated against `schema`.
        """
        self._require_enabled()
        raw = await self._provider.chat_json(system, user)
        return self.parse_structured(raw, schema)

    @staticmethod
    def parse_structured(raw: str, schema: type[T]) -> T:
        try:
            data = json.loads(raw)
        except ValueError as exc:
            raise LLMInvalidResponseError("The AI service returned invalid JSON.") from exc
        if not isinstance(data, dict):
            raise LLMInvalidResponseError("The AI service returned invalid JSON.")
        try:
            return schema.model_validate(data)
        except ValidationError as exc:
            # Field names/locations only — never the offending values, which may
            # be (or echo) resume content.
            fields = sorted({".".join(str(p) for p in err["loc"]) for err in exc.errors()})
            logger.warning(
                "LLM output failed validation: schema=%s fields=%s", schema.__name__, fields
            )
            raise LLMInvalidResponseError(
                "The AI service response did not match the expected format."
            ) from exc

    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Embed `texts` (batched by the provider). Input is truncated per item."""
        self._require_enabled()
        clipped = [text[: self._max_input_chars] for text in texts]
        return await self._provider.embed(clipped)

    async def aclose(self) -> None:
        await self._provider.aclose()


def build_llm_service(settings: Settings) -> LLMService:
    """Construct the default (OpenAI-compatible) service from application settings."""
    provider = OpenAIProvider(
        api_key=settings.OPENAI_API_KEY,
        model=settings.OPENAI_MODEL,
        embedding_model=settings.OPENAI_EMBEDDING_MODEL,
        base_url=settings.OPENAI_BASE_URL,
        timeout_seconds=settings.LLM_TIMEOUT_SECONDS,
        max_retries=settings.LLM_MAX_RETRIES,
        retry_base_delay_seconds=settings.LLM_RETRY_BASE_DELAY_SECONDS,
    )
    return LLMService(
        provider,
        enabled=settings.LLM_ENABLED,
        max_input_chars=settings.LLM_MAX_INPUT_CHARS,
    )
