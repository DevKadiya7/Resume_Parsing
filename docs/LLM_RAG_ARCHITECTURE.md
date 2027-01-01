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
| **3** | pgvector migration, `embedding_chunks`, chunking, `EmbeddingService`, caching, cosine search (done) | SQLite tests + PostgreSQL/pgvector integration tests |
| **4** | Retrieval, context assembly, grounded answers: `/rag/retrieve`, `/rag/ask` (done; chunking was Phase 3) | Mocked LLM + PostgreSQL/pgvector tests |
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

## 12. Phase 3 — implemented (embeddings + pgvector)

Retrieval **infrastructure only**: resumes are chunked, embedded and stored, and chunks can be searched by
cosine similarity. There is no answer generation, no RAG prompt assembly and no chat — those are Phases 4 and 6.

```mermaid
flowchart TD
    A["resume_id"] --> B["cleaned text (cached on resumes.extracted_text)"]
    B --> C["section split: summary / skills / education / experience / projects / certifications / other"]
    C --> D["personal_info block dropped, emails / phones / URLs redacted"]
    D --> E["sentence-safe chunks with overlap, duplicates dropped"]
    E --> F{"same text + model + dimension + chunking version already stored?"}
    F -- "yes and not force" --> R["return stored (reused=true), no provider call"]
    F -- no --> G["reuse stored vectors for unchanged chunk text (any resume)"]
    G --> H["embed only the remaining chunks, in batches"]
    H --> I["validate count, dimension, finite values"]
    I --> J["one transaction: delete old chunks, insert new"]
    J --> K["ready for retrieval"]
    H -- "timeout / provider error / bad vector" --> Z["error response, existing rows untouched"]
```

**Components** (`backend/app/`)

| File | Role |
|---|---|
| `services/chunking_service.py` | Section detection, contact-detail redaction, sentence-safe packing with overlap, de-duplication, content hashes. Pure, deterministic, no I/O. |
| `services/llm/embedding_provider.py` | `EmbeddingProvider` interface and `LLMEmbeddingProvider`: wraps `LLMService` (so it inherits timeouts, retry with backoff, disabled/not-configured handling), batches, and validates every vector. |
| `services/llm/embedding_cache_service.py` | Persistent cache lookup (stored vectors by content hash + model + dimension) and an in-process LRU for job descriptions and search queries. |
| `services/llm/embedding_service.py` | Orchestration: generate, status, embed a query, search. Per-resume in-process lock. |
| `repositories/embedding_chunk_repository.py` | The only SQL for `embedding_chunks`: atomic replace, cache lookup, summary, cosine search. |
| `models/embedding_chunk.py`, `db/vector_type.py` | The table and a `vector(1536)` column type (pgvector on PostgreSQL, JSON text on SQLite). |
| `api/v1/embeddings.py`, `schemas/embedding.py` | The four endpoints. |
| `alembic/versions/202610010001_add_embedding_chunks.py` | Enables the `vector` extension, creates the table and the HNSW index. |

**Endpoints** (rate-limited by `RATE_LIMIT_EMBEDDINGS`, default `20/minute`; status is not limited)

| Method and path | Purpose |
|---|---|
| `POST /api/v1/embeddings/resumes/{resume_id}/generate` | Generate or reuse chunk embeddings. Body optional: `{"force": false}`. |
| `POST /api/v1/embeddings/jobs/generate` | Embed a job description (`description`, `include_vector`). Not stored; cached in-process. |
| `GET /api/v1/embeddings/resumes/{resume_id}/status` | `not_generated`, `ready` or `stale` (+ `stale_reasons`). Works with the LLM disabled. |
| `POST /api/v1/embeddings/search` | `query`, `top_k` (1-50), optional `resume_ids`, `sections`, `min_score`. Returns chunks with cosine scores. |

**Design decisions**

- **Separate from TF-IDF.** Embeddings live only in `embedding_chunks.embedding`. `resumes.resume_vector` (TF-IDF bytes for
  classification and matching) is never read or written by this code; both systems remain independent.
- **Privacy.** The block before the first heading (name, contact lines) is never embedded; for resumes with no headings
  the leading name/contact lines are dropped. Inside embedded sections, emails, phone numbers and URLs become
  `[email]`, `[phone]`, `[link]`. Chunk text is stored exactly as sent. Job descriptions and queries are redacted the same way.
  This is pattern-based: a name written inside an experience paragraph is not detected.
- **Versioning and staleness.** Every row records `embedding_model`, `embedding_dimension`, `content_hash` (of the chunk text),
  `source_hash` (of the resume text) and `chunking_version` (`chunking-v1:<size>:<overlap>`). Changing the model, the dimension,
  the chunk size/overlap or the algorithm makes stored rows stale and the next `generate` replaces them. A resume's chunks are
  always replaced as one set, so they never mix models.
- **Caching.** Key = `(sha256(chunk text), model, dimension)`. Identical text in another resume, or after a re-upload,
  costs no provider call. `force` bypasses the cache.
- **Failure safety.** All vectors are produced and validated before anything is written; the write is one transaction
  (delete + insert). A provider timeout/error, a wrong dimension or a database error leaves existing embeddings unchanged.
  Resume rows, PDFs, cached text, TF-IDF vectors and `resume_extractions` are never modified.
- **Search.** On PostgreSQL: `embedding <=> :query` (cosine distance) ordered ascending, using the HNSW index
  (`vector_cosine_ops`); score = `1 - distance`. Metadata filters (resume ids, sections, minimum score) are SQL conditions.
  Only vectors of the current model and dimension are compared. On SQLite (tests only) the same similarity is computed in Python.
- **No fallback.** Unlike extraction there is no non-LLM substitute for an embedding: with `LLM_ENABLED=false` the generating and
  searching endpoints return 503, and nothing is stored.

**Configuration** (all optional; defaults shown)

| Variable | Default | Meaning |
|---|---|---|
| `OPENAI_EMBEDDING_MODEL` | `text-embedding-3-small` | Embedding model, recorded with each vector |
| `EMBEDDING_DIMENSIONS` | `1536` | Required vector length; **must equal the column size** (`vector(1536)`) |
| `EMBEDDING_BATCH_SIZE` | `64` | Chunks per provider request |
| `CHUNK_SIZE_CHARS` / `CHUNK_OVERLAP_CHARS` | `800` / `100` | Chunk size and overlap (overlap < half the size) |
| `EMBEDDING_MAX_CHUNKS_PER_RESUME` | `200` | Larger resumes are rejected (422), not silently truncated |
| `EMBEDDING_QUERY_CACHE_SIZE` | `256` | In-process LRU entries for job descriptions and queries |
| `RATE_LIMIT_EMBEDDINGS` | `20/minute` | Rate limit for generate/search |

**Known limitations**

- The dimension is fixed in the schema. A model with another size needs a new migration (and re-embedding); the service
  refuses to store mismatched vectors (503) rather than guessing.
- The HNSW index is approximate and filters are applied after the index scan, so a very selective filter combined with a
  small `top_k` can return fewer rows than exist. Exact (sequential) scans are used by the planner for small tables.
- The in-process lock and LRU are per process. Two processes regenerating one resume at once: one gets 409 and retries.
- **Development database image.** `backend/docker-compose.yml` now builds `db` from `backend/docker/postgres/Dockerfile`:
  `postgres:16-alpine` plus pgvector 1.0.0 compiled on the same Alpine base. The official Debian-based
  `pgvector/pgvector:pg16` image was deliberately *not* used: an existing volume created by the Alpine image has text
  indexes ordered by musl, and Debian's glibc orders them differently (`amcheck` reported "item order invariant violated for
  index skills_name_key" on a copy of the real dev volume), so it would need a REINDEX or dump/restore. Building on Alpine
  keeps existing volumes valid. The first `docker compose up --build` compiles pgvector (about 7 minutes); the named volume
  `postgres_data` is reused as is, and `alembic upgrade head` then runs the pgvector migration. The isolated test database is
  `backend/docker-compose.pgvector-test.yml` (Debian image, fresh volume, so no such issue).
- No authentication yet (Phase 7): any caller can search any resume's chunks, which contain resume text.
- Embedding quality, and retrieval relevance on real resumes, have not been evaluated against the live API.

## 13. Phase 4 — implemented (RAG: retrieval and grounded answers)

Answers a recruiter's question from stored resume chunks, with references to the chunks used. It reuses Phase 3
end to end (query embedding and its cache, pgvector cosine search, the same filters) and adds **no table and no migration**.

```mermaid
flowchart TD
    Q["question + resume_ids + filters"] --> V{"resume_ids given, or RAG_ALLOW_UNSCOPED_QUERIES?"}
    V -- no --> E422["422: resume_ids required"]
    V -- yes --> EM["embed question (redacted, cached)"]
    EM --> S["pgvector cosine search: top_k, min_score, resume + section filters, current model only"]
    S --> C["context builder: rank order, whole chunks, character budget, numbered sources"]
    C --> N{"any chunk?"}
    N -- no --> NC["status no_context - chat model NOT called"]
    N -- yes --> L["chat model, JSON: answerable, answer, used_sources"]
    L --> VAL{"valid JSON, non-empty answer, every cited id was sent?"}
    VAL -- no --> E502["502 - answer discarded"]
    VAL -- "answerable=false" --> IC["status insufficient_context"]
    VAL -- yes --> A["status answered + sources (resume, chunk, section, score)"]
```

**Endpoints** (`RATE_LIMIT_RAG`, default `10/minute`)

| Endpoint | Purpose |
|---|---|
| `POST /api/v1/rag/retrieve` | Retrieval and context assembly only: the numbered chunks (with text and scores) that `ask` would send. No chat call. |
| `POST /api/v1/rag/ask` | Retrieval, then a grounded answer with `sources` = exactly the cited chunks. |

Request: `question` (required), `resume_ids`, `sections`, `top_k` (1-20), `min_score`, `max_context_chars`. Unset numbers use the
server defaults below. Response fields common to both: `retrieved_count`, `context_chars`, `context_truncated`,
`resume_ids_without_embeddings`, `embedding_model`. `ask` adds `status` (`answered` | `insufficient_context` | `no_context`),
`answer`, `sources[]` (`source_id`, `resume_id`, `chunk_id`, `chunk_index`, `section`, `score`), `chat_model`, `prompt_version`.

**Behaviour**

- **Threshold and top-k** are applied in SQL (`distance <= 1 - min_score`, `LIMIT top_k`). Only vectors from the current embedding
  model and dimension are compared.
- **Context budget** (`RAG_MAX_CONTEXT_CHARS`, default 6000; a request may lower it but not raise it; also bounded by
  `LLM_MAX_INPUT_CHARS`): chunks are added in rank order and never cut. A chunk that does not fit is skipped and a smaller, lower-ranked
  one may still be used; `context_truncated` reports that something was left out. The budget is in **characters**, not tokens.
- **Grounding.** The system prompt says to use only the numbered sources and to set `answerable=false` otherwise. The output must be
  JSON of the expected shape, the answer non-empty and at most `RAG_MAX_ANSWER_CHARS`, with at least one citation, and every cited id must
  be one that was sent. Anything else is a 502 and nothing from it is returned. `sources` lists only cited chunks. The citation check
  proves an answer points at sent chunks; it does **not** prove the answer text is faithful to them.
- **Irrelevant or empty.** Nothing above `min_score` gives `no_context` without calling the chat model (no cost); a model that says the
  sources do not answer gives `insufficient_context` with no answer and no sources.
- **Prompt injection.** Retrieved text is untrusted: it sits inside `<untrusted_document>` in numbered `<source>` blocks, delimiter look-alikes
  (including `</source>` and a forged `<source id=...>`) are replaced by `[removed]` in sources and in the question, and the prompt says
  source text is data. Delimiters cannot make injection impossible; what bounds harm is that the model has no tools, cannot change which
  resumes are searched, and cannot cite a source that was not sent. Tests cover forged blocks, forged citations and an obeying model.
- **Privacy.** Only embedded chunk text is ever used, and Phase 3 never embeds the name/contact block, so answers cannot include email or phone
  numbers. Logs hold ids, counts, sizes and timings only - never the question, resume text or answer.
- **Errors.** AI disabled/not configured 503, provider error 502, timeout 504, invalid request or missing scope 422.

**Configuration** (defaults shown)

| Variable | Default | Meaning |
|---|---|---|
| `RAG_TOP_K` | `6` | Chunks retrieved (max 20 per request) |
| `RAG_MIN_SCORE` | `0.25` | Minimum cosine similarity. **A starting value for `text-embedding-3-small`, not calibrated** - tune on real questions |
| `RAG_MAX_CONTEXT_CHARS` | `6000` | Context budget in characters |
| `RAG_MAX_QUESTION_CHARS` | `1000` | Longest accepted question |
| `RAG_MAX_RESUME_IDS` | `50` | Most distinct resume ids per question |
| `RAG_MAX_ANSWER_CHARS` | `4000` | Longest accepted answer |
| `RAG_ALLOW_UNSCOPED_QUERIES` | `false` | Allow questions with no `resume_ids` (search every resume) |
| `RATE_LIMIT_RAG` | `10/minute` | Rate limit for both endpoints |

### Security limitation (read this before enabling anything)

**There is no authentication or ownership yet (Phase 7). `resume_ids` is a search filter, not authorization**: any caller can name any
resume id and read that resume's chunk text through `/rag/retrieve` or a summary of it through `/rag/ask`. This is a single-tenant
design until Phase 7; it must not be described or deployed as multi-tenant. Mitigations that exist today, none of them access control:
global (all-resume) questions are refused unless `RAG_ALLOW_UNSCOPED_QUERIES=true` (default `false`); at most `RAG_MAX_RESUME_IDS` ids per
request; unknown ids are not a 404, and unknown and not-yet-embedded resumes are reported together so the endpoint does not confirm which
ids exist (it still confirms which have embeddings); contact details are never in the context; rate limiting.

**Known limitations**

- Threshold, prompt wording and answer quality have not been evaluated against the live model; only mocked answers are tested.
- Single turn only: no conversation memory (Phase 6). "Compare every candidate" questions are bounded by `top_k` and the budget.
- Filtered HNSW search can return fewer rows than exist (Phase 3 limitation).
- A model can still produce a cited but unfaithful answer; citations make it checkable, not correct.
