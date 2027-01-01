import enum
from functools import lru_cache

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Environment(str, enum.Enum):
    DEVELOPMENT = "development"
    TESTING = "testing"
    PRODUCTION = "production"


class Settings(BaseSettings):
    """Centralized application settings.

    All values can be overridden via environment variables or a `.env`
    file in the backend root. `ENVIRONMENT` selects which env file is
    loaded by default (see `.env.example` / `.env.test` / `.env.production`);
    an explicit `.env` (or real environment variables, which always win)
    still overrides it. See `.env.example` for the full variable list.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=True,
        extra="ignore",
    )

    ENVIRONMENT: Environment = Environment.DEVELOPMENT

    APP_NAME: str = "Resume Parsing Service"
    APP_VERSION: str = "0.1.0"
    DEBUG: bool = False

    DATABASE_URL: str = "postgresql+asyncpg://resume_user:resume_password@localhost:5432/resume_db"

    UPLOAD_DIRECTORY: str = "uploads"
    MAX_FILE_SIZE: int = 10 * 1024 * 1024  # 10 MB — business-rule limit for a PDF upload
    MAX_REQUEST_SIZE: int = 12 * 1024 * 1024  # 12 MB — hard cap on any request body, enforced

    ALLOWED_HOSTS: str = "*"
    ALLOWED_ORIGINS: str = "*"

    RATE_LIMIT_UPLOAD: str = "20/minute"
    RATE_LIMIT_PARSE: str = "20/minute"
    # LLM calls cost money per request, so they get their own, tighter limit.
    RATE_LIMIT_LLM: str = "10/minute"
    # Embedding generation/search call the (paid) embeddings API.
    RATE_LIMIT_EMBEDDINGS: str = "20/minute"
    # RAG answers cost an embedding plus a chat completion per request.
    RATE_LIMIT_RAG: str = "10/minute"

    LOG_FORMAT: str = "text"  # "text" (human-readable console) or "json" (structured)

    # Directory holding the Phase 1 model artifacts (role_classifier.joblib,
    # tfidf_vectorizer.joblib, label_encoder.joblib, metadata.json). Relative
    # paths resolve against the backend root, matching UPLOAD_DIRECTORY.
    ML_ARTIFACTS_DIRECTORY: str = "ml/artifacts"
    # When True, a scikit-learn minor-version difference between training and
    # serving is fatal (503) instead of a warning. Off by default: pickled
    # estimators usually load across patch versions, and refusing to serve is
    # worse than a logged warning for a difference that is normally benign.
    ML_STRICT_VERSION_CHECK: bool = False

    # --- LLM integration (see docs/LLM_RAG_ARCHITECTURE.md) ----------------
    # Opt-in: with LLM_ENABLED=false (the default) no network call is ever
    # made and every pre-existing feature behaves exactly as before.
    LLM_ENABLED: bool = False
    # SecretStr so the key is masked in repr()/logs/tracebacks. Never has a
    # default value, and is only ever read from the environment / .env.
    OPENAI_API_KEY: SecretStr | None = None
    OPENAI_MODEL: str = "gpt-4o-mini"
    OPENAI_EMBEDDING_MODEL: str = "text-embedding-3-small"
    # Overridable for Azure/OpenAI-compatible gateways and for tests.
    OPENAI_BASE_URL: str = "https://api.openai.com/v1"
    LLM_TIMEOUT_SECONDS: float = Field(default=30.0, gt=0)
    LLM_MAX_RETRIES: int = Field(default=3, ge=0, le=10)
    LLM_RETRY_BASE_DELAY_SECONDS: float = Field(default=0.5, ge=0)
    # Hard cap on untrusted text placed in one prompt (cost + injection surface).
    LLM_MAX_INPUT_CHARS: int = Field(default=24000, ge=1000)

    # --- Embeddings / chunking (Phase 3) ------------------------------------
    # Every stored and returned vector is validated against this. The pgvector
    # column is `vector(1536)` (see the embedding_chunks migration), so
    # changing it to anything else needs a new migration - the default matches
    # text-embedding-3-small.
    EMBEDDING_DIMENSIONS: int = Field(default=1536, ge=8, le=2000)
    # Chunks sent to the provider per request; the provider adds its own cap.
    EMBEDDING_BATCH_SIZE: int = Field(default=64, ge=1, le=256)
    CHUNK_SIZE_CHARS: int = Field(default=800, ge=200, le=4000)
    CHUNK_OVERLAP_CHARS: int = Field(default=100, ge=0, le=1000)
    # A resume producing more chunks than this is rejected, not silently cut.
    EMBEDDING_MAX_CHUNKS_PER_RESUME: int = Field(default=200, ge=1, le=2000)
    # In-process cache of embedded job descriptions / search queries.
    EMBEDDING_QUERY_CACHE_SIZE: int = Field(default=256, ge=0)

    # --- RAG (Phase 4) -------------------------------------------------------
    RAG_TOP_K: int = Field(default=6, ge=1, le=20)
    # Minimum cosine similarity for a chunk to be used as context. 0.25 is a
    # starting point for text-embedding-3-small, NOT a calibrated value: tune it
    # on real questions. Raising it makes answers stricter.
    RAG_MIN_SCORE: float = Field(default=0.25, ge=-1.0, le=1.0)
    # Budget for the retrieved text placed in one prompt, in CHARACTERS (no
    # tokenizer dependency; roughly 4 characters per token for English).
    RAG_MAX_CONTEXT_CHARS: int = Field(default=6000, ge=500, le=24000)
    RAG_MAX_QUESTION_CHARS: int = Field(default=1000, ge=20, le=8000)
    RAG_MAX_RESUME_IDS: int = Field(default=50, ge=1, le=500)
    RAG_MAX_ANSWER_CHARS: int = Field(default=4000, ge=200, le=20000)
    # There is no authentication yet (Phase 7), so a question with no
    # `resume_ids` would search EVERY stored resume. That is refused unless this
    # is explicitly enabled. `resume_ids` filtering is scoping, NOT authorization.
    RAG_ALLOW_UNSCOPED_QUERIES: bool = False

    @staticmethod
    def _split_comma_separated(value: str) -> list[str]:
        return [item.strip() for item in value.split(",") if item.strip()]

    @property
    def allowed_hosts(self) -> list[str]:
        return self._split_comma_separated(self.ALLOWED_HOSTS)

    @property
    def allowed_origins(self) -> list[str]:
        return self._split_comma_separated(self.ALLOWED_ORIGINS)

    @model_validator(mode="after")
    def _validate_production_hardening(self) -> "Settings":
        if self.ENVIRONMENT == Environment.PRODUCTION:
            problems = []
            if self.DEBUG:
                problems.append("DEBUG must be False in production")
            if self.ALLOWED_HOSTS.strip() == "*":
                problems.append("ALLOWED_HOSTS must be set to explicit hostnames in production")
            if self.ALLOWED_ORIGINS.strip() == "*":
                problems.append("ALLOWED_ORIGINS must be set to explicit origins in production")
            if "localhost" in self.DATABASE_URL or "127.0.0.1" in self.DATABASE_URL:
                problems.append("DATABASE_URL still points at localhost in production")
            if problems:
                raise ValueError("Invalid production configuration: " + "; ".join(problems))
        return self


@lru_cache
def get_settings() -> Settings:
    return Settings()
