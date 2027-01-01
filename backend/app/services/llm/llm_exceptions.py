"""Errors raised by the LLM layer.

They subclass `AppException`, so the existing global handler turns them into
the usual `{"success": false, "message": ...}` envelope. Messages are
deliberately generic: they are shown to API clients and must never carry
upstream response bodies, prompts, resume text or credentials. Detail goes
to server logs (status codes and error classes only).
"""

from fastapi import status

from app.exceptions.custom_exceptions import AppException


class LLMError(AppException):
    """Base class for every LLM-layer failure."""

    status_code = status.HTTP_502_BAD_GATEWAY


class LLMDisabledError(LLMError):
    """`LLM_ENABLED` is false. Callers are expected to fall back, not surface this."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class LLMNotConfiguredError(LLMError):
    """The LLM is enabled but no API key is configured."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class LLMTimeoutError(LLMError):
    """The provider did not answer within the configured timeout (after retries)."""

    status_code = status.HTTP_504_GATEWAY_TIMEOUT


class LLMProviderError(LLMError):
    """The provider failed or rejected the request (after retries, where retryable).

    `retryable` records whether the failure class is one a retry could fix,
    which lets callers decide between falling back and giving up.
    """

    status_code = status.HTTP_502_BAD_GATEWAY

    def __init__(self, message: str, *, retryable: bool = False) -> None:
        super().__init__(message)
        self.retryable = retryable


class LLMInvalidResponseError(LLMError):
    """The model answered, but not with JSON that satisfies the expected schema.

    Never passed on to callers as data: raw model output is not trusted.
    """

    status_code = status.HTTP_502_BAD_GATEWAY


class EmbeddingError(LLMError):
    """The embeddings API answered with vectors the application cannot trust."""

    status_code = status.HTTP_502_BAD_GATEWAY


class EmbeddingDimensionError(EmbeddingError):
    """A vector's length differs from the configured `EMBEDDING_DIMENSIONS`."""


class NoEmbeddableContentError(AppException):
    """The resume has no text that can be embedded, or far too much of it."""

    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY


class EmbeddingConflictError(AppException):
    """Another request replaced this resume's embeddings at the same moment."""

    status_code = status.HTTP_409_CONFLICT


class RagScopeRequiredError(AppException):
    """A RAG question named no resumes while unscoped (all-resume) queries are disabled."""

    status_code = status.HTTP_422_UNPROCESSABLE_ENTITY


class EmbeddingConfigurationError(AppException):
    """Embedding settings contradict the database schema (a deployment problem)."""

    status_code = status.HTTP_503_SERVICE_UNAVAILABLE
