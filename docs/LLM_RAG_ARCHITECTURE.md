# LLM + RAG Architecture

Status: **living plan**. Phase 1 is implemented; later phases are proposed and
will be updated here as they land. Nothing below replaces existing behaviour —
every new capability is additive and sits behind `LLM_ENABLED`.

## 1. Existing architecture (audited)

Baseline measured before any change: backend **154 passed**, frontend **54 passed**.
(The README says 149 backend tests; it is out of date.)

```mermaid
flowchart LR
    FE["React 18 + Vite"] -->|Axios /api/v1| API["FastAPI routes<br/>api/v1/resume.py"]
    API --> SVC["Services"]
    SVC --> REPO["Repositories<br/>(only layer using AsyncSession)"]
    REPO --> DB[("PostgreSQL / SQLite in tests")]
    SVC --> PDF["text_extractor (PyMuPDF)"]
    SVC --> ML["MLModelService<br/>XGBoost + TF-IDF (8,000 feats)"]
    SVC --> PARSER["ParserService<br/>regex / spaCy / dateparser"]
```

Facts that constrain the design:

| Area | Finding | Consequence |
|---|---|---|
| Layering | Routes → services → repositories; DI wired in `api/deps.py` | New code follows the same shape |
| Errors | `AppException` subclasses → `{"success": false, "message": ...}` | LLM errors subclass `AppException` |
| Parsing | `ParserService.parse(bytes) -> ParsedResumeData` is pure; `ResumeParsingService` persists into 7 normalized tables | LLM extraction must output a schema convertible to `ParsedResumeData` so persistence and the existing endpoints are reused |
| Existing vectors | `resumes.resume_vector` = float32 **TF-IDF** (8,000 dims, classifier vocabulary); `resumes.extracted_text` caches PDF text | Semantic embeddings go in a **separate** table. TF-IDF columns are untouched |
| DB | Alembic head `202609100001`; tests use file-based SQLite with `create_all` | pgvector columns must be isolated, with a SQLite-safe fallback |
| Auth | **None.** No users table, no ownership on `resumes` | See §6: the "recruiter isolation" requirement needs an auth phase, not just a flag |
| Config | `core/config.py` `Settings` (pydantic-settings), production validator | New settings added there |
| Dependencies | `httpx` is pinned but only as a test dep; `openai`, `pgvector` not installed; `numpy==1.26.4` is pinned | See §7 |
| Working tree | Matching feature is uncommitted (9 modified, 8 untracked files) | Not touched; new code goes in new files |

## 2. Proposed architecture

```mermaid
flowchart TB
    subgraph New["New (additive)"]
        LLM["services/llm/llm_service.py<br/>provider abstraction"]
        EXT["extraction_service<br/>LLM resume parsing"]
        EMB["embedding_service"]
        JOB["job_analysis_service"]
        RAG["rag_service<br/>chunk · retrieve · ground"]
        CHAT["chat endpoint"]
    end
    LLM --> OAI["OpenAI over HTTPS<br/>(replaceable provider)"]
    EXT --> LLM
    EXT -->|fallback| PARSER["existing ParserService"]
    EMB --> LLM
    EMB --> VEC[("pgvector tables")]
    RAG --> EMB
    RAG --> VEC
    RAG --> LLM
    JOB --> LLM
    CHAT --> RAG
    MATCH["semantic matching<br/>scores computed in Python"] --> EMB
    MATCH --> JOB
    OLD["existing TF-IDF /match + XGBoost /classify"]:::keep
    classDef keep fill:#eef,stroke:#88a
```

### New components

| Module | Responsibility |
|---|---|
| `services/llm/llm_exceptions.py` | Typed errors → HTTP statuses, generic client messages |
| `services/llm/llm_service.py` | `LLMProvider` interface, `OpenAIProvider` (httpx), `LLMService` (JSON mode + Pydantic validation, retries, timeouts) |
| `services/llm/prompt_templates.py` | System prompts, untrusted-content wrapping |
| `services/llm/extraction_service.py` | PDF text → validated `LLMResumeExtraction` → `ParsedResumeData` |
| `services/llm/embedding_service.py` | Batched, cached embeddings, model-version tracking |
| `services/llm/job_analysis_service.py` | JD → required/preferred skills, experience, role |
| `services/llm/rag_service.py` | Chunking, retrieval, context building, grounded answers |

### Key design decisions

1. **httpx directly, not the `openai` SDK.** `httpx` is already a dependency; calling two REST endpoints
   (`/chat/completions`, `/embeddings`) needs no SDK, avoids a large transitive dependency tree
   (the project already fought a numpy/thinc conflict), and makes tests trivial with `httpx.MockTransport`.
   The `LLMProvider` interface keeps this swappable.
2. **LLM never produces numbers that rank people.** Scores are computed in Python from embeddings, skill
   set overlap and experience arithmetic. The LLM only extracts structure and writes explanations.
3. **`LLM_ENABLED` defaults to `false`.** The brief's example shows `true`, but a default of `true` with
   no key would make every fresh clone start in a broken state. Opt-in is the safe default.
4. **Everything from a resume is untrusted data.** Wrapped in delimiters, system prompt states it is data,
   output is schema-validated. Prompt-injection tests are part of the suite.

## 3. Database changes (planned)

All additive. No existing column or table is altered or dropped.

| Table | Purpose |
|---|---|
| `resume_extractions` (**Phase 2, implemented**) | Append-only, versioned. `resume_id` (FK, cascade), `version` (unique per resume), `extraction_method` (`llm`/`regex`), `status` (`completed`/`degraded`), `fallback_reason`, `model_name`, `pipeline_version` (prompt or parser version), `schema_version`, `content_hash` (sha256 of cleaned text), `source_chars`, `truncated`, `ungrounded_dropped`, `extracted_data` (JSON/JSONB), `extraction_timestamp` |
| `embedding_chunks` | `resume_id`, `chunk_index`, `section`, `text`, `content_hash`, `embedding_model`, `dimensions`, `embedding` (pgvector `vector(N)`, or `LargeBinary` on SQLite) |
| `job_descriptions` | `owner_id`, `text`, `analysis` JSON, `embedding` |
| `chat_sessions` / `chat_messages` | Conversation context, owner-scoped |
| `users` (Phase 7) | Required for ownership; `resumes.owner_id` added nullable then backfilled |

pgvector isolation: the embedding column type is chosen by a `TypeDecorator` that renders `vector(N)` on
PostgreSQL and `LargeBinary` on SQLite; the similarity query lives in one repository method with a
PostgreSQL path (`<=>` cosine distance, HNSW index) and a Python brute-force path for SQLite tests. The
migration creates the extension only on PostgreSQL. Cached by `content_hash` + `embedding_model`, so
unchanged content is never re-embedded.

## 4. LLM workflow

```mermaid
sequenceDiagram
    participant R as Route
    participant X as ExtractionService
    participant L as LLMService
    participant P as Provider (OpenAI)
    R->>X: resume_id
    X->>X: cached text → clean → truncate
    X->>L: complete_json(system, wrapped resume, schema)
    L->>P: POST /chat/completions (timeout, retry w/ backoff)
    P-->>L: JSON text
    L->>L: json.loads → Pydantic validate
    alt invalid / unavailable / disabled
        X->>X: fall back to regex ParserService
    end
    X-->>R: ParsedResumeData + method + model metadata
```

## 5. RAG workflow

```mermaid
flowchart LR
    Q["Question / JD"] --> QP["Query processing"] --> QE["Embed query"]
    QE --> S["Cosine search<br/>top-K + metadata filter + owner filter"]
    S --> C["Context builder<br/>numbered sources, size-capped, PII-minimized"]
    C --> G["LLM: answer ONLY from sources,<br/>say 'not found' otherwise"]
    G --> A["Answer + source references"]
```

Chunking is section-aware (experience entries, projects and skills stay whole; split on sentence boundaries
only when a section exceeds the size cap). Contact details are not placed in the LLM context unless the
question needs them.

## 6. Security considerations

- **API key**: `SecretStr`, read from the environment only, never logged, never in Docker layers or git.
- **Prompt injection**: untrusted text delimited and declared as data; validated output; no tool execution;
  an LLM response can never change who may see what.
- **Authorization — a gap that must be called out.** The repository has no authentication and no resume
  ownership. The brief requires that one recruiter can never see another's candidates. That cannot be
  satisfied by a filter alone; it needs users, tokens and `owner_id` on resumes/jobs/chunks, with every
  retrieval query scoped by owner **in SQL**. This is scheduled as its own phase (7) and, until it lands,
  the new RAG/chat endpoints must be considered **single-tenant only**. I will not describe them as
  access-controlled before then.
- **PII**: chunks sent to the LLM exclude email/phone/address by default; logs record ids, sizes, model,
  latency, token counts — never prompt or resume content.
- **Cost / abuse**: per-endpoint rate limits (slowapi, already present), input size caps, timeouts,
  hash-based caching.
- **Errors**: provider errors map to generic messages (`503 AI service unavailable`); upstream bodies are
  logged at most as status codes.

## 7. Dependencies

| Package | Phase | Reason |
|---|---|---|
| `httpx` (move from test to runtime) | 1 | Provider HTTP client |
| `pgvector` (Python) | 3 | SQLAlchemy `Vector` type; must be compatible with numpy 1.26.4 (to verify) |
| `pgvector/pgvector` Postgres image | 3 | Replaces `postgres:16-alpine` in docker-compose |
| JWT lib | 7 | Auth |

## 8. Migration strategy

New Alembic revisions chained after `202609100001`; each reversible; none edits an existing revision.
SQLite tests keep using `create_all`, with the vector column degrading to `LargeBinary`.

## 9. Phased plan

| Phase | Scope | Verifiable by |
|---|---|---|
| **1** | Config, LLM provider abstraction, exceptions, prompt templates, retries/timeouts, mockable | Unit tests with `MockTransport` (done) |
| **2** | LLM extraction schema + `ExtractionService` + `/llm/parse-resume`, regex fallback, `resume_extractions` table | Mocked-LLM API tests (done) |
| 3 | pgvector migration, `embedding_chunks`, `EmbeddingService`, caching | SQLite tests + a PostgreSQL integration test |
| 4 | Chunking, retrieval, RAG service, `/semantic-search` | Mocked embeddings |
| 5 | Job analysis + semantic ranking with Python-computed weighted scores, explanations | Deterministic score tests |
| 6 | Chat endpoint + sessions | Grounding / injection tests |
| 7 | Authentication + ownership + scoping of every retrieval | Cross-tenant tests |
| 8 | Frontend pages (AI analysis, JD analysis, ranking, chat, dashboard stats) | Vitest |
| 9 | Docker, CI, docs (`LLM_SETUP`, `RAG_PIPELINE`, `API_DOCUMENTATION`, `DATABASE_DESIGN`, `TESTING`), README | CI green |

Open question for the owner: Phase 7 changes existing API behaviour (endpoints become authenticated).
That is the one place where "preserve existing functionality" conflicts with the security requirement;
my proposal is to ship it behind an `AUTH_ENABLED` flag so existing tests and the current UI keep working.

## 10. Phase 1 — implemented

See `backend/app/services/llm/` and `backend/tests/test_llm_service.py`.

- Settings: `LLM_ENABLED` (default `false`), `OPENAI_API_KEY` (secret), `OPENAI_MODEL`,
  `OPENAI_EMBEDDING_MODEL`, `OPENAI_BASE_URL`, `LLM_TIMEOUT_SECONDS`, `LLM_MAX_RETRIES`,
  `LLM_RETRY_BASE_DELAY_SECONDS`, `LLM_MAX_INPUT_CHARS`.
- Retries (exponential backoff + jitter, honours `Retry-After`) on timeouts, connection errors, 429 and 5xx;
  never on other 4xx.
- Responses are parsed and validated against a Pydantic model; invalid output raises
  `LLMInvalidResponseError` and is never passed on.

## 11. Phase 2 — implemented

`POST /api/v1/llm/parse-resume` with `{"resume_id", "force": false, "save_to_parsed_tables": false}`.

```mermaid
flowchart TD
    A["resume_id"] --> B["cleaned text (cached on resumes.extracted_text)"]
    B --> C{"identical completed result stored?<br/>same hash, method, model, prompt/parser ver, schema ver"}
    C -- "yes and not force" --> R["return stored version (reused=true)"]
    C -- no --> D{"LLM_ENABLED?"}
    D -- no --> X["regex ParserService"]
    D -- yes --> L["LLM, JSON, Pydantic validation, grounding filter"]
    L -- "timeout / provider / invalid / not configured" --> X
    L -- ok --> S["store version N+1, status=completed, method=llm"]
    X --> T["store version N+1: method=regex, status=completed (LLM off) or degraded (+fallback_reason)"]
```

- **Reuse key**: `(resume_id, content_hash, method, model_name, pipeline_version, schema_version)`, `status=completed` only.
  Changing the model, prompt version, schema version or text produces a new version; `force` always does.
  A `degraded` row is never served as a clean result.
- **Grounding** (`services/llm/grounding.py`): after validation, claims that cannot be found in the resume text are dropped
  and counted in `ungrounded_dropped`: invented email/phone/links/name, skills, companies, institutions, certification and
  project names, dates whose year does not occur in the resume, and summaries that do not match the text.
  It filters; it cannot detect a real fact attached to the wrong place.
- **Hyperlinks**: URLs that exist only as PDF link annotations are appended to the text the model (and grounding) see.
- **Legacy compatibility**: `data` is the new rich shape, `parsed` is the same result as `ParsedResumeData`.
  Legacy tables are written only if `save_to_parsed_tables=true` *and* the resume has not been parsed; existing parsed
  data is never overwritten and the old `/parse` endpoint is unchanged. Soft skills and languages are not mapped into the
  legacy `skills` catalog; partial dates (`2020`, `2020-05`) become the first day of that period, as the existing parser does.
- **Concurrency**: identical concurrent requests for one resume are serialised in-process, so the LLM is called once.
  Across processes a duplicate version is possible (harmless: the `(resume_id, version)` unique constraint plus retry keeps
  version numbers consistent).
- **Rate limit**: `RATE_LIMIT_LLM` (default `10/minute`).
