# Resume Parsing Service

[![Backend CI](https://github.com/DevKadiya7/Resume_Parsing/actions/workflows/backend.yml/badge.svg)](https://github.com/DevKadiya7/Resume_Parsing/actions/workflows/backend.yml)
![Python](https://img.shields.io/badge/python-3.12-blue)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115-009688)
![SQLAlchemy](https://img.shields.io/badge/SQLAlchemy-2.0-red)
![scikit-learn](https://img.shields.io/badge/scikit--learn-1.5-F7931E)
![React](https://img.shields.io/badge/React-18-61DAFB)
![License](https://img.shields.io/badge/license-MIT-green)

## Project Overview

An **AI-powered Resume Screening and Candidate Matching System**. A
production-hardened FastAPI backend accepts PDF resumes, stores them,
extracts structured information, classifies each resume into a likely
role/industry with a **locally-trained scikit-learn/XGBoost model**, and
ranks resumes against a job description with **TF-IDF cosine similarity**. A
React frontend consumes those APIs end to end (upload, parse, browse,
search, classify, rank, manage).

On top of that sits an **LLM-based structured-extraction foundation**: an
optional endpoint that sends a resume's text to an OpenAI-compatible API,
validates the answer with Pydantic, filters out anything the resume does not
actually support, and stores the result as a **versioned record**. It is
**off by default** (`LLM_ENABLED=false`), and whenever it is disabled or
fails, the original regex/spaCy parser produces the result instead — so the
application works fully with no API key.

> **Scope of the LLM work so far.** Implemented: the provider layer,
> structured resume extraction, resume embeddings with PostgreSQL pgvector
> (chunking, versioned storage, caching, cosine-similarity search), and RAG
> question answering over resume chunks with source references.
> **Not implemented yet:** semantic candidate matching, a recruitment chatbot
> (no conversation memory), any frontend UI for the LLM features, and
> authentication — **until then every endpoint is single-tenant and
> `resume_ids` is a filter, not authorization**. See the [Roadmap](#roadmap).

This is the **single README for `backend/`, `backend/ml/`, and `frontend/`**;
none of those subdirectories has its own. The design of the LLM/RAG upgrade
is tracked in [docs/LLM_RAG_ARCHITECTURE.md](docs/LLM_RAG_ARCHITECTURE.md).

**Why classical ML for classification and matching?** A resume's category is
a bounded, well-defined multi-class problem — exactly the shape TF-IDF + a
gradient-boosted tree model is good at — so a small (~2.4 MB), self-hosted,
sub-100ms model does the job with no per-request cost, latency, or
data-privacy exposure. **Classification (`/classify`) and TF-IDF matching
(`/match`) never call an external AI API.** Only the optional
`POST /api/v1/llm/parse-resume` endpoint does, and only when you enable it —
in that case the resume's text is sent to the configured provider.

<!--
Screenshots (placeholder — add real captures before publishing):
  docs/screenshots/dashboard.png      — frontend Dashboard page
  docs/screenshots/upload-flow.png    — drag-and-drop upload -> parse walkthrough
  docs/screenshots/swagger-ui.png     — backend Swagger UI at /docs
-->

## Key Features

Everything listed here is implemented and covered by automated tests.

- **PDF resume upload and text extraction** — PDF-only, 10 MB limit, UUID storage names, PyMuPDF text extraction.
- **Structured resume parsing (NLP + regex)** — personal info, skills, education, experience, projects, certifications and social links via regex, spaCy and dateparser.
- **LLM-powered structured resume extraction** — `POST /api/v1/llm/parse-resume` (optional, off by default).
- **Pydantic response validation** — every LLM answer must satisfy a schema; malformed output is rejected, never trusted.
- **Grounding checks** — emails, phones, links, names, skills, employers, institutions and similar claims that cannot be found in the resume text are dropped and counted.
- **Automatic regex fallback** — used when the LLM is disabled, unconfigured, times out, errors, or returns invalid output.
- **Versioned extraction storage** — every run is a new row in `resume_extractions` with its method, model, prompt version, status and timestamp; identical work is reused, not repeated.
- **Resume embeddings with pgvector** — resumes are split into sections and chunks (contact details removed first), embedded, and stored in `embedding_chunks` (`vector(1536)`, HNSW cosine index); unchanged text is never re-embedded. Requires `LLM_ENABLED=true` and a pgvector-enabled PostgreSQL.
- **Cosine-similarity chunk search** — `POST /api/v1/embeddings/search` with resume/section filters. Retrieval only: no answer generation yet.
- **RAG question answering** — `POST /api/v1/rag/ask` retrieves the most relevant resume chunks, asks the LLM to answer from them only, and returns the answer with source references (resume, chunk, section, score); answers that do not cite what was sent are rejected. `POST /api/v1/rag/retrieve` returns just the context.
- **XGBoost resume classification** — 34 classes, top-K predictions with confidence (existing).
- **TF-IDF candidate matching** — rank all resumes against a job description (existing).
- **FastAPI REST APIs** — list/search/filter/statistics/download/delete, rate limiting, security headers, request IDs.
- **PostgreSQL and SQLAlchemy** — async SQLAlchemy 2.0, Alembic migrations.
- **Docker support** — multi-stage backend image, Docker Compose with Postgres.
- **Automated testing** — 460 backend tests (423 on SQLite + 37 on real PostgreSQL/pgvector) and 54 frontend tests (see [Testing](#testing)).

## Technology Stack

| Area | Technology |
|------|-----------|
| Language | Python 3.12 |
| API | FastAPI, Uvicorn |
| LLM access | OpenAI API (chat completions) called through **HTTPX** — no OpenAI SDK; provider interface is replaceable |
| Database | PostgreSQL (SQLite for tests) |
| ORM / migrations | SQLAlchemy 2.0 (async), Alembic |
| Validation | Pydantic v2 |
| NLP / parsing | PyMuPDF, spaCy, dateparser, regex |
| ML | XGBoost, scikit-learn (TF-IDF), joblib, NumPy |
| Frontend | React 18, Vite, Tailwind CSS, Axios, React Router, React Hook Form |
| Packaging | Docker, Docker Compose |
| Testing / quality | Pytest, Vitest + React Testing Library, black, isort, flake8, mypy, GitHub Actions |

## Monorepo Structure

```
Resume_Parsing/
├── backend/     # FastAPI + SQLAlchemy 2.0 + PostgreSQL API (see "Backend" below)
│   └── ml/      # Offline ML pipeline: notebooks + trained artifacts (see "Machine Learning Pipeline")
├── frontend/    # React + Vite + Tailwind CSS UI (see "Frontend" below)
├── docs/        # LLM/RAG upgrade architecture and phased plan
├── .github/workflows/backend.yml   # CI: lint -> test -> Docker build
├── LICENSE
└── README.md    # you are here
```

`archive/` (the raw training corpus this pipeline was built from) is
**not** part of the repository — see [Machine Learning Pipeline](#machine-learning-pipeline)
for where it comes from and why.

## Quick Start

```bash
git clone <this-repo>
cd Resume_Parsing

# 1. Backend (Postgres + API) — http://localhost:8000
cd backend
cp .env.example .env
docker compose up --build -d

# 2. Frontend — http://localhost:5173
cd ../frontend
cp .env.example .env
npm install
npm run dev
```

The AI classification model is **pre-trained and committed** at
`backend/ml/artifacts/` (~2.4 MB) — no training step is required to run the
app. `POST /api/v1/resumes/{id}/classify` works immediately after
`docker compose up`. The LLM extraction endpoint also works immediately — with
the LLM off (the default) it uses the regex parser; see
[LLM Configuration](#llm-configuration) to enable the LLM.

---

# Backend

A production-hardened backend that accepts PDF resumes, stores them, extracts
structured information from them, and exposes that data through a searchable,
paginated API. By default extraction is done entirely with PyMuPDF (text),
regex (patterns), spaCy (name NER, optional), and dateparser (dates); an
optional LLM extraction path (off by default) adds richer, validated output
and falls back to that same parser on any failure. Built end-to-end with
Clean Architecture (**API → Services → Repositories → Database**), a fully
async SQLAlchemy 2.0 stack, and a CI pipeline that lints, type-checks, tests,
and builds the Docker image on every push.

### Original Build Phases

| Phase | Scope |
|-------|-------|
| **1 — Foundation** | Project setup, PostgreSQL integration, PDF upload, clean architecture |
| **2 — Parsing engine** | Regex/spaCy/dateparser extraction into 7 normalized tables |
| **3 — Management APIs** | Paginated listing, multi-field search, filtering, statistics, delete, download |
| **4 — Production hardening** | Security, structured logging, config-per-environment, performance, CI/CD, Docker |
| **5 — AI classification** | EDA → feature engineering → model training/evaluation (`backend/ml/`), `POST /{id}/classify`, lazy/thread-safe model loading, React classification UI |

### Architecture Diagram

```mermaid
flowchart TB
    Client(["Client"])

    subgraph MW["Middleware stack (outer → inner)"]
        direction TB
        TH["TrustedHostMiddleware"]
        SL["RequestSizeLimitMiddleware"]
        CORS["CORSMiddleware"]
        RID["RequestIDMiddleware"]
        LOG["RequestLoggingMiddleware"]
        SEC["SecurityHeadersMiddleware"]
        TH --> SL --> CORS --> RID --> LOG --> SEC
    end

    subgraph API["API layer (app/api/v1/resume.py)"]
        direction TB
        R1["POST /resumes/upload"]
        R2["POST /resumes/:id/parse"]
        R3["GET /resumes, /search, /statistics"]
        R4["GET /resumes/:id, /details, /parsed, /download"]
        R5["DELETE /resumes/:id"]
        R6["POST /resumes/:id/classify"]
        R7["POST /resumes/match"]
        R8["POST /llm/parse-resume"]
    end

    subgraph SVC["Service layer (business logic)"]
        direction TB
        S1["UploadService"]
        S2["ResumeParsingService"]
        S3["ParserService + extractors/*\n(pure — no DB/disk)"]
        S4["ResumeManagementService"]
        S5["ResumeClassificationService"]
        S6["ResumeMatchingService\n(TF-IDF + cosine similarity)"]
        S7["ExtractionService<br/>reuse check · LLM · validate · ground<br/>regex fallback · versioned store"]
    end

    subgraph LLMX["LLM layer (app/services/llm) — optional, LLM_ENABLED=false by default"]
        direction TB
        L1["LLMService<br/>enabled flag · input cap · Pydantic validation"]
        L2["OpenAIProvider (HTTPX)<br/>timeouts · retries · backoff"]
        L3(["OpenAI-compatible API"])
        L1 --> L2
        L2 -.-> L3
    end

    subgraph REPO["Repository layer (only layer touching the session)"]
        direction TB
        RP1["ResumeRepository"]
        RP2["ParsedResumeRepository"]
        RP3["ResumeExtractionRepository"]
    end

    subgraph ML["MLModelService (app/services/ml_model_service.py)"]
        direction TB
        MLL["Lazy, thread-safe singleton loader\n(one instance for process lifetime)"]
        MLA[("ml/artifacts/\nrole_classifier.joblib · tfidf_vectorizer.joblib\nlabel_encoder.joblib · metadata.json")]
        MLL -. "loads once, on first request" .-> MLA
    end

    DB[("PostgreSQL\nresumes · personal_info · education\nexperience · skills · resume_skills\ncertifications · projects · social_profiles\nresume_extractions")]
    FS[("Disk storage\nuploads/YYYY/MM/&lt;uuid&gt;.pdf")]

    Client --> TH
    SEC --> API
    R1 --> S1
    R2 --> S2
    R3 --> S4
    R4 --> S4
    R5 --> S4
    R6 --> S5
    R7 --> S6
    R8 --> S7
    S7 --> L1
    S7 -- "regex fallback" --> S3
    S7 --> RP1
    S7 -. "opt-in save" .-> RP2
    S7 --> RP3
    S7 --> FS
    S2 --> S3
    S1 --> RP1
    S2 --> RP1
    S2 --> RP2
    S4 --> RP1
    S4 --> RP2
    S5 --> RP1
    S5 --> ML
    S6 --> RP1
    RP1 --> DB
    RP2 --> DB
    RP3 --> DB
    S1 --> FS
    S4 --> FS
    S5 --> FS
    S6 --> FS
```

Every arrow crossing a layer boundary goes through an abstraction (a service
depends on a repository *interface*-shaped class, never a session; a route
depends on a service, never a repository) — see [Backend Design Decisions](#backend-design-decisions).
`ResumeClassificationService` reads the resume's PDF straight from disk and
extracts its text via the same `text_extractor` the parsing pipeline uses —
classification does **not** require the resume to be parsed first, and
never retrains or mutates the model. The **existing ML pipeline**
(classification, TF-IDF matching) and the **new LLM extraction pipeline** are
independent: the LLM layer never touches the classifier or the TF-IDF vectors,
and `ExtractionService` reuses the plain `ParserService` as its fallback.

### Features

- **Upload** — PDF-only, 10MB limit, UUID storage filenames, date-partitioned storage.
- **Parse** — personal info, skills, education, experience, projects, certifications, social profiles — regex/spaCy/dateparser, no LLM (`POST /{id}/parse`).
- **LLM Extraction (optional)** — `POST /api/v1/llm/parse-resume`: LLM → Pydantic validation → grounding filter → versioned storage, with automatic regex fallback. See [LLM Resume Extraction API](#llm-resume-extraction-api).
- **AI Classification** — predicts a resume's most likely role/industry (34 classes) with confidence-ranked top-K predictions, via a locally-trained scikit-learn/XGBoost model — see [Machine Learning Pipeline](#machine-learning-pipeline).
- **Candidate Matching** — ranks every uploaded resume against a pasted job description by TF-IDF + cosine similarity — real, computed scores; a resume that can't be scored is skipped, never shown with a fake 0.
- **List / Search / Filter** — pagination, sorting, 12 searchable fields, structural filters (`parsed`, `has_experience`, `minimum_experience`, ...).
- **Statistics** — corpus-wide counts and top skills/companies/colleges/degrees.
- **Delete / Download** — cascading delete (file + all parsed data), original-PDF download with correct headers.
- **Security** — TrustedHost + CORS + security headers, request-size limiting, per-endpoint rate limiting, path-traversal-safe filenames.
- **Observability** — request ID on every request/log line, request timing, structured (JSON) or human-readable logs, a health check that actually checks the database and disk.
- **Environments** — validated, fail-fast settings for development/testing/production.
- **CI/CD** — lint + test + Docker build on every push/PR.

### Technology Stack

**API runtime:** Python 3.12 · FastAPI · Uvicorn · SQLAlchemy 2.0 (async) ·
Alembic · PostgreSQL · Pydantic v2 · PyMuPDF · spaCy · dateparser · slowapi ·
scikit-learn · XGBoost · joblib · NumPy · HTTPX (LLM provider calls)

**Tooling:** Docker · Docker Compose · Pytest · black · isort · flake8 ·
mypy · GitHub Actions

**Offline ML pipeline only** (`backend/ml/requirements.txt` — not installed
into the API runtime): pandas · SciPy · matplotlib · seaborn · Jupyter/nbconvert

### Folder Structure

```
backend/
├── app/
│   ├── api/
│   │   ├── deps.py                       # DI wiring for the whole dependency graph
│   │   └── v1/
│   │       ├── resume.py                 # upload, parse, list/search/stats, detail, delete, download, classify, match
│   │       └── llm.py                    # POST /llm/parse-resume
│   ├── core/
│   │   ├── config.py                     # Settings (env-validated), Environment enum
│   │   ├── logger.py                     # Text/JSON logging, request-ID injection
│   │   ├── request_context.py            # ContextVar carrying the current request ID
│   │   └── rate_limiter.py               # Shared slowapi Limiter
│   ├── db/database.py                    # Async engine, session factory, Base
│   ├── models/                           # SQLAlchemy 2.0 ORM models
│   │   ├── resume.py                     #   Resume, ResumeStatus
│   │   ├── resume_extraction.py          #   ResumeExtraction (versioned LLM/regex results) + enums
│   │   ├── personal_info.py              #   PersonalInfo (1:1 with Resume)
│   │   ├── social_profile.py             #   SocialProfile, SocialPlatform
│   │   ├── education.py / experience.py
│   │   ├── skill.py                      #   Skill (global catalog), ResumeSkill (join table)
│   │   ├── certification.py / project.py
│   ├── repositories/                     # Only layer that touches the DB session
│   │   ├── resume_repository.py          #   CRUD + find_all/search/statistics/delete
│   │   ├── parsed_resume_repository.py   #   Parsed-data aggregate: save (transactional) + fetch
│   │   └── resume_extraction_repository.py #  Versioned extractions: reuse lookup + next-version insert
│   ├── services/
│   │   ├── upload_service.py             # Validation, storage, persistence
│   │   ├── parser_service.py             # Pure: PDF bytes -> ParsedResumeData
│   │   ├── resume_parsing_service.py     # Orchestration: fetch, dedupe-guard, parse, persist
│   │   ├── resume_management_service.py  # Orchestration: list/search/detail/stats/delete/download
│   │   ├── resume_classification_service.py  # Orchestration: fetch resume, extract text, classify
│   │   ├── resume_matching_service.py    # Orchestration: fetch every resume, extract text, rank vs. a JD
│   │   ├── ml_model_service.py           # Lazy, thread-safe model/vectorizer/encoder loader + predict
│   │   ├── llm/                          # Optional LLM layer
│   │   │   ├── llm_service.py            #   Provider interface, OpenAIProvider (HTTPX), LLMService
│   │   │   ├── llm_exceptions.py         #   Typed errors -> generic HTTP messages
│   │   │   ├── prompt_templates.py       #   Prompts, untrusted-text wrapping, prompt version
│   │   │   ├── extraction_service.py     #   LLM extraction, fallback, reuse, versioning
│   │   │   └── grounding.py              #   Drops claims the resume text does not support
│   │   └── extractors/                   # One module per extraction concern
│   ├── schemas/                          # Pydantic v2 request/response + internal criteria
│   │   ├── classification.py             # ClassificationResponse, RolePredictionSchema
│   │   ├── matching.py                   # MatchRequest, MatchResponse, CandidateMatchSchema
│   │   └── llm_extraction.py             # LLMResumeExtraction, ParseResumeLLMRequest, ExtractionResponse
│   ├── utils/                            # file_utils, skills, date_utils, query_params, experience_calculator
│   ├── middleware/
│   │   ├── request_id_middleware.py
│   │   ├── logging_middleware.py
│   │   ├── security_headers_middleware.py
│   │   ├── size_limit_middleware.py
│   │   └── exception_handler.py          # Global exception handlers -> consistent JSON errors
│   ├── exceptions/custom_exceptions.py   # AppException hierarchy (incl. ModelUnavailableException, InvalidTopKException)
│   └── main.py                           # FastAPI app, middleware stack, routes, lifespan
├── ml/                                    # Offline ML pipeline — see "Machine Learning Pipeline"
│   ├── 01_build_dataset.ipynb            # Synthetic tech-role generation + merge with real corpus -> CSV
│   ├── 02_train_classifier.ipynb         # EDA, cleaning, feature engineering, training, evaluation, export
│   ├── ai-resume-screening-system.ipynb  # Reference notebook (baseline this pipeline is compared against)
│   ├── requirements.txt                  # Training-only deps (NOT installed into the API runtime)
│   ├── data/                              # Generated by 01_*.ipynb — gitignored, reproducible via a fixed seed
│   └── artifacts/                         # Committed — what the API actually loads at runtime
│       ├── role_classifier.joblib
│       ├── tfidf_vectorizer.joblib
│       ├── label_encoder.joblib
│       ├── metadata.json
│       ├── serving_features.py           # Canonical clean_resume() training used
│       └── serving_contract.json         # Golden samples asserting API/training agreement
├── uploads/                              # PDF storage, partitioned uploads/<year>/<month>/
├── tests/                                # 460 tests: 423 on temp-file SQLite (no Docker, no paid API calls) + 37 PostgreSQL/pgvector integration tests (skipped without the test container)
├── alembic/                               # Migrations (async env.py)
├── Dockerfile                             # multi-stage, non-root, HEALTHCHECK
├── docker-compose.yml
├── .dockerignore                          # Keeps .venv/, notebooks, tests, local uploads out of the image
├── pyproject.toml                         # black/isort/mypy config
├── .flake8
├── requirements.txt
└── .env.example / .env.test / .env.production
```

### Installation and Setup

Two ways to run the backend: [Docker](#running-with-docker) (simplest) or
[locally](#running-locally). The frontend setup is in [Frontend](#frontend).

```bash
git clone https://github.com/DevKadiya7/Resume_Parsing.git
cd Resume_Parsing/backend
cp .env.example .env        # PowerShell: Copy-Item .env.example .env
```

### Running with Docker

```bash
docker compose up --build
```

Starts Postgres (with a healthcheck-gated startup) and the API on
`http://localhost:8000`. The image is a multi-stage build: dependencies
(including the spaCy model) are installed in a `builder` stage with the full
build toolchain, and only the resulting virtualenv + app code are copied into
the slim, non-root `runtime` stage — which also carries a `HEALTHCHECK`
hitting `/health`. `backend/ml/artifacts/` (the ~2.4 MB trained model) is
copied in as ordinary app code — `.dockerignore` explicitly keeps out
`.venv/`, the training notebooks, `ml/data/` (the regenerable merged
dataset), `tests/`, and any local `.env`/`uploads/` content, so the image
stays close to just "runtime code + trained model." `requirements.txt`
installs `xgboost-cpu`, not `xgboost` — the standard PyPI `xgboost` wheel
bundles GPU support and pulls in `nvidia-nccl-cu13` (~250 MB) as a hard
dependency even though this service only ever does CPU inference; measured
via an actual `docker compose build`, that single swap took the image from
**1.12 GB to 750 MB**.

### Running Locally

From `backend/`, after copying `.env.example` to `.env`:

```bash
# 1. Postgres. Either use the compose service...
docker compose up -d db
#    ...and edit DATABASE_URL in .env: .env.example points at host "db" (the
#    in-compose hostname); from your own machine use "localhost":
#    DATABASE_URL=postgresql+asyncpg://resume_user:resume_password@localhost:5432/resume_db

# 2. Virtual environment and dependencies
python -m venv .venv
source .venv/Scripts/activate   # Windows Git Bash; PowerShell: .venv\Scripts\Activate.ps1; Linux/macOS: source .venv/bin/activate
pip install -r requirements.txt
python -m spacy download en_core_web_sm   # optional: enables NER-based name fallback

# 3. Migrations, then the API (http://localhost:8000, docs at /docs)
alembic upgrade head
uvicorn app.main:app --reload
```

Then the frontend, in a second terminal: `cd frontend && cp .env.example .env && npm install && npm run dev`
(http://localhost:5173).

### Environment Variables

| Variable | Description | Default |
|----------|-------------|---------|
| `ENVIRONMENT` | `development` \| `testing` \| `production` — gates production hardening checks | `development` |
| `APP_NAME` | Service name shown in OpenAPI docs | `Resume Parsing Service` |
| `DEBUG` | Enables SQL echo + `DEBUG`-level logging | `False` |
| `DATABASE_URL` | Async SQLAlchemy URL (`asyncpg` driver) | `postgresql+asyncpg://...` |
| `UPLOAD_DIRECTORY` | Root directory PDFs are written to (date-partitioned beneath it) | `uploads` |
| `MAX_FILE_SIZE` | Max PDF size in bytes (business-rule check) | `10485760` (10 MB) |
| `MAX_REQUEST_SIZE` | Hard cap on any request body, checked before routing | `12582912` (12 MB) |
| `ALLOWED_HOSTS` | Comma-separated allowed `Host` headers; `*` in dev, explicit list required in production | `*` |
| `ALLOWED_ORIGINS` | Comma-separated CORS origins; `*` in dev, explicit list required in production | `*` |
| `RATE_LIMIT_UPLOAD` | slowapi rate-limit string for `POST /upload` | `20/minute` |
| `RATE_LIMIT_PARSE` | slowapi rate-limit string for `POST /{id}/parse` | `20/minute` |
| `LOG_FORMAT` | `text` (console) or `json` (structured, for log aggregators) | `text` |
| `ML_ARTIFACTS_DIRECTORY` | Where `MLModelService` loads the model/vectorizer/encoder/metadata from; relative paths resolve against the backend root | `ml/artifacts` |
| `ML_STRICT_VERSION_CHECK` | If `True`, a scikit-learn minor-version mismatch between training and serving is a fatal 503 instead of a logged warning | `False` |
| `RATE_LIMIT_LLM` | slowapi rate-limit string for `POST /llm/parse-resume` (LLM calls cost money, so it is tighter) | `10/minute` |
| `RATE_LIMIT_EMBEDDINGS` | slowapi rate-limit string for the embedding generate/search endpoints | `20/minute` |
| `EMBEDDING_DIMENSIONS`, `EMBEDDING_BATCH_SIZE`, `CHUNK_SIZE_CHARS`, `CHUNK_OVERLAP_CHARS`, `EMBEDDING_MAX_CHUNKS_PER_RESUME`, `EMBEDDING_QUERY_CACHE_SIZE` | Embedding and chunking settings — see [Embeddings API](#embeddings-api-phase-3) | `1536`, `64`, `800`, `100`, `200`, `256` |
| `RATE_LIMIT_RAG` | slowapi rate-limit string for `/rag/retrieve` and `/rag/ask` | `10/minute` |
| `RAG_TOP_K`, `RAG_MIN_SCORE`, `RAG_MAX_CONTEXT_CHARS`, `RAG_MAX_QUESTION_CHARS`, `RAG_MAX_RESUME_IDS`, `RAG_MAX_ANSWER_CHARS`, `RAG_ALLOW_UNSCOPED_QUERIES` | RAG settings — see [RAG API](#rag-api-phase-4) | `6`, `0.25`, `6000`, `1000`, `50`, `4000`, `false` |
| `LLM_*`, `OPENAI_*` | LLM integration — see [LLM Configuration](#llm-configuration) | LLM **off** |

Three files are provided in `backend/`:
- **`.env.example`** — local development, copy to `.env`.
- **`.env.test`** — reference only; the test suite overrides settings in-process (see Testing below) and never reads this file.
- **`.env.production`** — a template to fill in and rename; `Settings` refuses to start with `ENVIRONMENT=production` if `DEBUG`, `ALLOWED_HOSTS`, `ALLOWED_ORIGINS`, or `DATABASE_URL` are still left at permissive/local defaults.

### LLM Configuration

All LLM settings are environment variables (or entries in `backend/.env`),
defined in `app/core/config.py`. **`LLM_ENABLED` defaults to `false`**: with
it off, no network call to any AI service is ever made, and every feature
behaves as it did before the LLM layer existed.

| Variable | Description | Default |
|----------|-------------|---------|
| `LLM_ENABLED` | Master switch. When `false`, `/llm/parse-resume` uses the regex parser | `false` |
| `OPENAI_API_KEY` | API key. Read only from the environment, masked in logs/`repr`, never has a default. Leave blank to run without the LLM | *(unset)* |
| `OPENAI_MODEL` | Chat model used for extraction (recorded on every stored result) | `gpt-4o-mini` |
| `OPENAI_EMBEDDING_MODEL` | Embedding model name. **Reserved for a later phase** — nothing calls embeddings yet | `text-embedding-3-small` |
| `OPENAI_BASE_URL` | Base URL; override for an OpenAI-compatible gateway | `https://api.openai.com/v1` |
| `LLM_TIMEOUT_SECONDS` | Per-request timeout (must be > 0) | `30.0` |
| `LLM_MAX_RETRIES` | Retries after the first attempt, with exponential backoff and jitter; 0–10 | `3` |
| `LLM_RETRY_BASE_DELAY_SECONDS` | Backoff base delay (doubles each retry; a `Retry-After` header is honoured, capped at 30 s) | `0.5` |
| `LLM_MAX_INPUT_CHARS` | Hard cap on resume text placed in one prompt (min 1000); longer text is cut and the response reports `truncated: true` | `24000` |
| `RATE_LIMIT_LLM` | Rate limit for the LLM endpoint | `10/minute` |

To try it, set these in `backend/.env` (never commit that file — it is
git-ignored) and restart the API:

```env
LLM_ENABLED=true
OPENAI_API_KEY=<your key here>
```

Retries apply to timeouts, connection errors and `408/409/429/500/502/503/504`
responses; other 4xx responses (bad key, bad request) fail immediately. Error
messages returned to clients are generic and never include prompts, resume
text, upstream response bodies or keys; logs record only ids, status codes,
latency and token counts.

> **Privacy:** with the LLM enabled, resume text (up to `LLM_MAX_INPUT_CHARS`)
> is sent to the configured provider. Resume text is treated as untrusted
> input: it is delimited as data, the system prompt tells the model never to
> follow instructions inside it, and the answer is schema-validated and
> grounded before use. This reduces, but cannot eliminate, prompt-injection
> risk. The provider layer has been exercised only against mocked HTTP in the
> test suite, not against the live OpenAI API.

### Database Migration

```bash
alembic upgrade head                              # apply all migrations
alembic revision --autogenerate -m "Description"  # after changing a model
```

| Migration | Adds |
|-----------|------|
| `202608040001_initial` | `resumes` |
| `202608040002_add_parsed_resume_tables` | `personal_info`, `social_profiles`, `education`, `experience`, `skills`, `resume_skills`, `certifications`, `projects` — all FK'd to `resumes.id` with `ON DELETE CASCADE` |
| `202608040003_add_query_indexes` | Indexes on every sorted/filtered/searched column |
| `202609100001_cache_extracted_text` | `resumes.extracted_text` and `resumes.resume_vector` — lazy caches for classification/matching |
| `202609200001_add_resume_extractions` | `resume_extractions` — versioned LLM/regex extraction results (additive; downgrade drops only this table) |
| `202610010001_add_embedding_chunks` | `vector` extension (PostgreSQL), `embedding_chunks` with an HNSW cosine index (additive; downgrade drops only this table and keeps the extension). **Needs a pgvector-enabled PostgreSQL** — see [Embeddings API](#embeddings-api-phase-3) |

### Database Design — `resume_extractions`

One new table; no existing table or column was changed. Rows are
**append-only**: a new extraction adds `version = max + 1` for that resume
instead of overwriting, so earlier results stay available for comparison and
a bad run can be diagnosed.

| Column | Meaning |
|--------|---------|
| `id` | UUID primary key |
| `resume_id` | FK → `resumes.id`, `ON DELETE CASCADE` (deleting a resume deletes its extractions) |
| `version` | 1, 2, 3 … per resume; **unique with `resume_id`** (`uq_resume_extractions_resume_version`) |
| `extraction_method` | `llm` or `regex` |
| `status` | `completed` (the intended pipeline produced it) or `degraded` (LLM was wanted but failed; regex result stored) |
| `fallback_reason` | `llm_timeout`, `llm_provider_error`, `llm_invalid_response`, `llm_not_configured`, `llm_error`; `NULL` unless degraded |
| `model_name` | Chat model that produced it; `NULL` for regex |
| `pipeline_version` | Prompt version (`resume-extraction-v1`) for LLM rows, parser version (`regex-parser-v1`) for regex rows |
| `schema_version` | Version of the stored JSON shape (currently `1`) |
| `content_hash` | sha256 of the resume's cleaned text — what the result was derived from |
| `source_chars`, `truncated` | Text length and whether it was cut to `LLM_MAX_INPUT_CHARS` |
| `ungrounded_dropped` | Items the model produced that the resume text did not support and were discarded |
| `extracted_data` | The validated extraction (`JSON`; `JSONB` on PostgreSQL) |
| `extraction_timestamp` | When the row was written (timezone-aware, indexed) |

Indexes: `resume_id`, `extraction_timestamp`, and `(resume_id, content_hash)`
for the reuse lookup. The original PDF stays on disk and its cleaned text
stays cached in `resumes.extracted_text`; an extraction never modifies either.
**Versioning and reprocessing:** bumping the prompt version, parser version,
schema version, or changing the model makes every stored result non-reusable,
so the next request creates a new version; `force: true` does the same on
demand. Stored rows are never deleted by the application except through the
resume's cascade. The migration was verified with an Alembic upgrade /
downgrade / re-upgrade cycle on SQLite; the PostgreSQL (`JSONB`) variant has
not yet been exercised against a live Postgres.

### Testing

```bash
cd backend
pip install -r requirements.txt
pytest -v
```

**460 tests: 423 need no Docker/Postgres and make no paid API calls; 37 (`test_embeddings_postgres.py`, `test_rag_postgres.py`) need the pgvector test container and are reported as *skipped* — never passed — when it is not running:**

```bash
docker compose -f docker-compose.pgvector-test.yml up -d --wait   # PostgreSQL 16 + pgvector on 127.0.0.1:5433, own volume
pytest -v -rs                                                      # PGVECTOR_TEST_URL overrides the server
```

The PostgreSQL tests create and drop their own throwaway database on that server. The 423 others use an in-memory-per-process,
file-based SQLite database (not `:memory:` + a single shared connection,
which can't run overlapping transactions — see the comment in
`backend/tests/conftest.py`) and a `tmp_path` upload directory, wired in via
FastAPI dependency overrides so production code paths run unmodified.
`PRAGMA foreign_keys=ON` is explicitly enabled on every test connection
(SQLite ignores `ON DELETE CASCADE` otherwise) so cascade-delete is tested
against the real constraint, not silently skipped.

| File | Covers |
|------|--------|
| `test_health.py` | Root + health endpoint (DB/upload-dir/version/uptime) |
| `test_upload.py` | Valid upload, reject non-PDF, reject oversized, reject missing |
| `test_parser_service.py` | Extraction unit tests: multi-page, missing sections, corrupted/encrypted/empty PDFs, skill/email/phone parsing |
| `test_parse_api.py` | Parse/get-parsed HTTP flows, corrupted/encrypted/empty PDF (422), missing-on-disk (500), duplicate parse (409), not-found (404) |
| `test_resume_management.py` | Pagination, sorting, filtering, search (single + combined fields), statistics, delete (incl. a direct-DB orphaned-row check across every child table), download |
| `test_llm_service.py` | LLM layer (44): HTTPX transport via `MockTransport`, retries/backoff/`Retry-After`, timeouts, missing key, malformed responses, embeddings parsing, `LLM_ENABLED` flag, Pydantic validation, prompt-injection delimiting, no key/prompt in logs |
| `test_llm_extraction.py` | Extraction (73): schema + date parsing, grounding, LLM-on and LLM-off behaviour, regex fallback for every failure type, reuse/force/versioning, concurrency, legacy-table compatibility, original-PDF preservation, cascade delete, request validation, and an Alembic upgrade/downgrade cycle on SQLite |
| `test_chunking.py` | Embedding chunker: sections, overlap, sentence safety, size limit, contact-detail removal, empty/malformed text, duplicate chunks, determinism |
| `test_embeddings.py` | Embedding provider validation/batching/failures, generation, reuse, cache, model change, failure safety, status, job embedding, search ranking and filters, API validation (fake provider, SQLite) |
| `test_embeddings_postgres.py` | **Real PostgreSQL + pgvector** (needs the test container, otherwise *skipped*): migration upgrade/downgrade, `vector(1536)` storage, wrong-dimension rejection, cosine ordering and scores, metadata filters, HNSW index use, rollback, cascade, end-to-end API |
| `test_rag.py` | RAG (SQLite, mocked model): prompt building, thresholds, top-k, resume/section filters, context budget, scope refusal, source-reference correctness, `no_context`/`insufficient_context`, malformed or ungrounded output, provider/timeout errors, prompt-injection attempts, log hygiene |
| `test_rag_postgres.py` | **Real PostgreSQL + pgvector** (skipped without the test container): exact scores and ordering, SQL-side threshold/top-k/filters, cited chunks exist in the database, injection and failure cases, end-to-end upload → embed → ask |
| `test_extraction_quality.py` | Regression tests for real-world extraction quality problems |
| `test_classification.py` | Model loading (lazy, cached, thread-safe-concurrent), prediction correctness/sorting, `top_k` validation, missing/corrupted/version-mismatched artifacts (503), the `/classify` endpoint end to end (200/404/422/503), no internal detail leaked in error bodies |
| `test_matching.py` | A more-relevant resume ranks above a less-relevant one (real content, not just "does it 200"), scores sorted/distinct/real, `top_n`, empty corpus, `job_description` length validation (422), an unscorable resume is skipped — never returned with a fake 0 score |
| `test_edge_cases.py` | Large (multi-page) resume, tiny resume, Unicode resume, duplicate upload, concurrent upload |
| `test_security.py` | Request ID, response-time header, security headers, CORS, 413 on oversized body, filename sanitization/rejection |
| `test_file_utils.py` | Filename safety helpers as pure unit tests |
| `test_config.py` | Production settings validation, comma-separated env parsing |
| `test_rate_limiting.py` | The shared rate limiter actually blocks after its configured limit |

`test_classification.py` skips itself (rather than failing) if
`backend/ml/artifacts/` is absent — real Phase 1 artifacts are used instead
of a mock, so these tests catch the actual shipped model failing to load,
not just an interface contract.

Code quality — all clean on this codebase (run from `backend/`):

```bash
black --check app tests
isort --check-only app tests
flake8 app tests
mypy app
```

Frontend (from `frontend/`): `npm test` (54 tests), `npm run lint`, `npm run build`.
The automated suites never call the real OpenAI API; the LLM is replaced by a
scripted fake provider (`tests/fixtures/fake_llm.py`) or `httpx.MockTransport`.

### API Documentation

Swagger UI: `http://localhost:8000/docs` · ReDoc: `/redoc` · raw schema: `/openapi.json`.
Every endpoint has a `summary`, a `description`, a `response_model`, documented
error responses, and — for the response bodies clients most need to
understand — a worked JSON example embedded via `json_schema_extra`.

#### Endpoints

| Method | Path | Description |
|--------|------|--------------|
| GET | `/` | Service info |
| GET | `/health` | DB connectivity, upload-dir check, version, uptime |
| POST | `/api/v1/resumes/upload` | Upload a PDF resume (rate-limited) |
| GET | `/api/v1/resumes` | List resumes — pagination, sorting, filters |
| GET | `/api/v1/resumes/search` | Multi-field partial/case-insensitive search |
| GET | `/api/v1/resumes/statistics` | Corpus-wide aggregate statistics |
| POST | `/api/v1/llm/parse-resume` | Extract structured data with the LLM (regex fallback), stored as a versioned result — body `{"resume_id": "...", "force": false, "save_to_parsed_tables": false}` |
| POST | `/api/v1/resumes/match` | Rank every resume against a job description (TF-IDF + cosine similarity) — body `{"job_description": "...", "top_n": null}` |
| POST | `/api/v1/resumes/{resume_id}/parse` | Parse an uploaded resume (rate-limited) |
| POST | `/api/v1/resumes/{resume_id}/classify` | Predict role/industry — `?top_k=N` (default 3); works without parsing first |
| GET | `/api/v1/resumes/{resume_id}/parsed` | Fetch parsed data (404 if not parsed yet) |
| GET | `/api/v1/resumes/{resume_id}/details` | Metadata + full nested parsed data |
| GET | `/api/v1/resumes/{resume_id}/download` | Download the original PDF |
| GET | `/api/v1/resumes/{resume_id}` | Single resume's metadata |
| DELETE | `/api/v1/resumes/{resume_id}` | Delete (file + metadata + parsed data, cascades) |

> **Route-ordering note:** `/search` and `/statistics` are registered before
> the dynamic `/{resume_id}` in `app/api/v1/resume.py` — otherwise FastAPI
> would try to parse "search"/"statistics" as a UUID and 422 instead of
> reaching the real handler.

### Example Requests

```bash
# Upload
curl -X POST http://localhost:8000/api/v1/resumes/upload \
  -F "file=@jane_doe_resume.pdf;type=application/pdf"

# Parse
curl -X POST http://localhost:8000/api/v1/resumes/3fa85f64-5717-4562-b3fc-2c963f66afa6/parse

# Classify — top 3 predicted roles by default
curl -X POST "http://localhost:8000/api/v1/resumes/3fa85f64-5717-4562-b3fc-2c963f66afa6/classify?top_k=3"

# LLM extraction — uses the regex parser unless LLM_ENABLED=true
curl -X POST http://localhost:8000/api/v1/llm/parse-resume \
  -H "Content-Type: application/json" \
  -d '{"resume_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6"}'

# Match — rank every uploaded resume against a job description
curl -X POST http://localhost:8000/api/v1/resumes/match \
  -H "Content-Type: application/json" \
  -d '{"job_description": "Backend Developer with strong Python and FastAPI experience."}'

# List — page 2, 10 per page, newest first, only parsed resumes
curl "http://localhost:8000/api/v1/resumes?page=2&page_size=10&sort=created_at&order=desc&parsed=true"

# Search — Python developers who worked at Google
curl "http://localhost:8000/api/v1/resumes/search?skill=python&company=google"

# Statistics
curl "http://localhost:8000/api/v1/resumes/statistics"

# Delete
curl -X DELETE http://localhost:8000/api/v1/resumes/3fa85f64-5717-4562-b3fc-2c963f66afa6

# Download
curl -OJ http://localhost:8000/api/v1/resumes/3fa85f64-5717-4562-b3fc-2c963f66afa6/download
```

### Example Responses

<details>
<summary><code>POST /api/v1/resumes/{id}/classify</code> → 200</summary>

```json
{
  "resume_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "predicted_role": "DATA-ENGINEER",
  "confidence": 0.612431,
  "top_predictions": [
    {"role": "DATA-ENGINEER", "confidence": 0.612431},
    {"role": "ML-ENGINEER", "confidence": 0.104882},
    {"role": "BACKEND-DEVELOPER", "confidence": 0.061237}
  ],
  "classifier_version": "XGBoost (balanced) (tuned) (2026-08-09T17:32:03+00:00)"
}
```

`confidence` values sum to 1 across **all 34 classes**, so they run lower
than a binary yes/no confidence would — a real prediction from a resume
that clearly reads as a mixed/generic profile can top out around 8-12%
rather than 90%+; see [ML Limitations](#ml-limitations). They rank
predictions reliably; they are not calibrated probabilities.
</details>

<details>
<summary><code>POST /api/v1/resumes/match</code> → 200</summary>

```json
{
  "results": [
    {
      "resume_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "filename": "jane_doe_resume.pdf",
      "match_score": 0.4123
    },
    {
      "resume_id": "8b3f1a2e-1234-4a5b-9c6d-7e8f9a0b1c2d",
      "filename": "john_smith_resume.pdf",
      "match_score": 0.2871
    }
  ],
  "total_candidates_scored": 2
}
```

`results` is sorted by `match_score` descending. A resume whose PDF text
couldn't be extracted is skipped entirely — it will not appear with a
`match_score` of 0, and is excluded from `total_candidates_scored`.
</details>

<details>
<summary><code>POST /api/v1/resumes/upload</code> → 201</summary>

```json
{
  "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "filename": "jane_doe_resume.pdf",
  "status": "UPLOADED",
  "created_at": "2026-08-05T10:15:30Z"
}
```
</details>

<details>
<summary><code>POST /api/v1/resumes/{id}/parse</code> → 200</summary>

```json
{
  "success": true,
  "resume_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "parsed": {
    "personal_info": {"full_name": "Jane Doe", "email": "jane.doe@example.com", "phone": "+1 555-123-4567", "address": "San Francisco, CA", "summary": "..."},
    "skills": ["Docker", "FastAPI", "Python", "SQL"],
    "education": [{"institution": "MIT", "degree": "B.Tech", "field_of_study": "Computer Science", "start_date": "2015-08-01", "end_date": "2019-05-01", "grade": "8.7 CGPA"}],
    "experience": [{"company": "Google", "job_title": "Software Engineer", "location": "Mountain View, CA", "start_date": "2020-01-01", "end_date": null, "is_current": true, "description": "..."}],
    "projects": [{"name": "Resume Parser", "description": "...", "technologies": "Python, FastAPI"}],
    "certifications": [{"name": "AWS Certified Solutions Architect", "issuer": "Amazon Web Services", "date": "2021-06-01"}],
    "social_profiles": [{"platform": "LINKEDIN", "url": "linkedin.com/in/janedoe"}]
  }
}
```
</details>

<details>
<summary><code>GET /api/v1/resumes</code> → 200</summary>

```json
{
  "page": 1, "page_size": 20, "total": 54,
  "items": [
    {"id": "3fa85f64-...", "filename": "jane_doe_resume.pdf", "status": "UPLOADED",
     "file_size": 245678, "content_type": "application/pdf", "is_parsed": true,
     "created_at": "2026-08-05T10:15:30Z", "updated_at": "2026-08-05T10:15:35Z"}
  ]
}
```
</details>

<details>
<summary><code>GET /api/v1/resumes/statistics</code> → 200</summary>

```json
{
  "total_resumes": 120, "parsed": 118, "pending": 2,
  "top_skills": [{"skill": "Python", "count": 85}],
  "top_companies": [{"company": "Google", "count": 12}],
  "top_colleges": [{"college": "MIT", "count": 9}],
  "most_common_degree": [{"degree": "B.Tech", "count": 40}]
}
```
</details>

<details>
<summary>Any error → consistent envelope</summary>

```json
{"success": false, "message": "Only PDF files are allowed."}
```

The same envelope applies to a **503** from `/classify` when the model is
unavailable — e.g. `{"success": false, "message": "Resume classification
service is currently unavailable."}` — deliberately generic: it never
reveals the artifacts' filesystem path or which specific file failed to
load (that detail is server-side logs only).
</details>

### RAG API (Phase 4)

Answers a question from stored resume chunks (Phase 3 embeddings) and says which chunks it used. Design and
limitations: [docs/LLM_RAG_ARCHITECTURE.md](docs/LLM_RAG_ARCHITECTURE.md#13-phase-4--implemented-rag-retrieval-and-grounded-answers).
Requires `LLM_ENABLED=true`, an API key, and resumes embedded via `/embeddings/resumes/{id}/generate`; otherwise `503`.

```bash
curl -X POST http://localhost:8000/api/v1/rag/ask -H "Content-Type: application/json" -d '{
  "question": "Who has FastAPI experience?",
  "resume_ids": ["3fa85f64-5717-4562-b3fc-2c963f66afa6"],
  "top_k": 6, "min_score": 0.25 }'
```
```json
{
  "status": "answered",
  "answer": "The candidate has built backend services with Python and FastAPI.",
  "sources": [
    { "source_id": 1, "resume_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "chunk_id": "b1a7c2de-9f3e-4d55-8a11-0c6e2f4d7a90", "chunk_index": 1,
      "section": "skills", "score": 0.8123 }
  ],
  "retrieved_count": 3, "context_chars": 1840, "context_truncated": false,
  "resume_ids_without_embeddings": [],
  "embedding_model": "text-embedding-3-small", "chat_model": "gpt-4o-mini",
  "prompt_version": "rag-answer-v1"
}
```
*(Illustrative shape; the tests use a scripted fake model, not live output.)*

- `status`: `answered`; `insufficient_context` (chunks found, none answers it — no answer, no sources); `no_context` (nothing above `min_score` — the chat model is **not** called).
- `POST /api/v1/rag/retrieve` takes the same body and returns the numbered context chunks (with text and scores) without calling the chat model.
- **Security limitation:** there is no authentication yet. `resume_ids` only narrows the search — **it is not authorization**; anyone can name any resume id. Questions without `resume_ids` are rejected (`422`) unless `RAG_ALLOW_UNSCOPED_QUERIES=true` (default `false`). Do not treat this service as multi-tenant before Phase 7.
- Answers are validated: malformed output, no citation, or a citation to a chunk that was not sent → `502`, nothing returned. This proves the answer points at provided chunks, not that it is faithful to them. `min_score=0.25` is an uncalibrated starting point.
- Contact details are never embedded, so they cannot appear in context or answers. Resume text in the context is treated as untrusted data (delimited, defused, schema-validated).
- The context budget (`RAG_MAX_CONTEXT_CHARS`) is in characters, not tokens.

### Embeddings API (Phase 3)

Retrieval infrastructure: chunk resumes, embed the chunks, store them in
PostgreSQL with pgvector and search them by cosine similarity. It does **not**
generate answers (RAG) or chat. Full design:
[docs/LLM_RAG_ARCHITECTURE.md](docs/LLM_RAG_ARCHITECTURE.md#12-phase-3--implemented-embeddings--pgvector)
and [docs/DATABASE_DESIGN.md](docs/DATABASE_DESIGN.md).

| Endpoint | Purpose |
|---|---|
| `POST /api/v1/embeddings/resumes/{resume_id}/generate` | Chunk, embed and store a resume. Idempotent: unchanged text/model/chunking returns `reused: true` with no provider call. `{"force": true}` regenerates. |
| `POST /api/v1/embeddings/jobs/generate` | Embed a job description (`description`, optional `include_vector`). Not stored; cached in-process. |
| `GET /api/v1/embeddings/resumes/{resume_id}/status` | `not_generated` / `ready` / `stale` (+ reasons). |
| `POST /api/v1/embeddings/search` | `query`, `top_k`, optional `resume_ids`, `sections`, `min_score` → chunks with cosine scores. |

Things to know

- **Needs an LLM key and pgvector.** With `LLM_ENABLED=false` (default) generate/search answer `503`; nothing is stored. The PostgreSQL server must provide pgvector. The dev `docker-compose.yml` builds `db` from `backend/docker/postgres/Dockerfile` (`postgres:16-alpine` + pgvector compiled on the same Alpine base; the first `docker compose up --build` takes several minutes). It is built on Alpine on purpose: an **existing** dev volume created by `postgres:16-alpine` keeps working, whereas the Debian-based `pgvector/pgvector` image orders text indexes differently and would need a `REINDEX`. `backend/docker-compose.pgvector-test.yml` is a separate, isolated Debian-based pgvector database on port 5433 for the integration tests.
- **Privacy.** The name/contact block is never embedded and emails, phone numbers and URLs inside sections are replaced by placeholders before text leaves the service. This is pattern-based, not a guarantee.
- **Safe failures.** Embeddings are validated (count, dimension, finite) and replaced in one transaction; a failed run leaves existing embeddings unchanged.
- **Independent of TF-IDF.** `/classify` and `/match` are untouched and still use TF-IDF/XGBoost; `resumes.resume_vector` is not used for embeddings.
- **Dimension is fixed at 1536** (the column size); another size needs a migration.
- No authentication yet, so anyone who can reach the API can search resume chunks.

### LLM Resume Extraction API

`POST /api/v1/llm/parse-resume` extracts structured candidate information
from an already-uploaded resume and stores it as a new **versioned** result.
It works with or without an LLM — see [LLM Configuration](#llm-configuration).
Rate-limited by `RATE_LIMIT_LLM`.

```mermaid
flowchart TD
    A["resume_id"] --> B["cleaned text (cached on resumes.extracted_text)"]
    B --> C{"identical completed result stored?<br/>same text, method, model, prompt/parser version, schema version"}
    C -- "yes, and not force" --> R["return stored version (reused: true)"]
    C -- no --> D{"LLM_ENABLED?"}
    D -- no --> X["regex ParserService"]
    D -- yes --> L["LLM, then Pydantic validation, then grounding filter"]
    L -- "timeout / provider error / invalid output / no key" --> X
    L -- ok --> S["store new version: method=llm, status=completed"]
    X --> T["store new version: method=regex<br/>completed (LLM off) or degraded (+ fallback_reason)"]
```

**Request body** (unknown fields are rejected with 422)

| Field | Type | Default | Meaning |
|-------|------|---------|---------|
| `resume_id` | UUID | required | An uploaded resume |
| `force` | bool | `false` | Re-run even if an identical reusable result exists; always creates a new version |
| `save_to_parsed_tables` | bool | `false` | Also write the result into the legacy parsed-data tables (so `GET /resumes/{id}/parsed` returns it) — **only if the resume has not been parsed yet**; existing parsed data is never overwritten |

**Response fields**

| Field | Meaning |
|-------|---------|
| `extraction_id`, `version` | Identity of the stored row; `version` counts up per resume |
| `extraction_method` | `llm` or `regex` — what actually produced `data` |
| `status` | `completed` or `degraded` (see below) |
| `fallback_reason` | Why the LLM result was not used (`llm_timeout`, `llm_provider_error`, `llm_invalid_response`, `llm_not_configured`, `llm_error`), else `null` |
| `model_name`, `pipeline_version`, `schema_version` | Provenance: model, prompt/parser version, JSON-shape version |
| `extraction_timestamp` | When the result was stored |
| `reused` | `true` if an existing identical result was returned instead of recomputed |
| `truncated` | `true` if the resume text exceeded `LLM_MAX_INPUT_CHARS` and was cut |
| `ungrounded_dropped` | How many model-produced items were discarded because the resume did not support them |
| `data` | The extraction: `candidate_name`, `email`, `phone`, `location`, `summary`, `skills`, `technical_skills`, `soft_skills`, `education`, `experience`, `projects`, `certifications`, `languages`, `linkedin`, `github`, `portfolio`. Missing values are `null` / `[]`, never invented |
| `parsed` | The same result as legacy `ParsedResumeData`, for existing consumers |
| `saved_to_parsed_tables`, `parsed_tables_skipped_reason` | Whether the legacy tables were written, or `already_parsed` if they were left alone |

**How it behaves**

- **LLM extraction.** The resume text (plus any hyperlink URLs found in the PDF's link annotations) is sent as delimited, untrusted data. The JSON answer must satisfy the Pydantic schema, then a **grounding filter** removes emails, phones, links, names, skills, employers, institutions, certification/project names, dates (by year) and summaries that cannot be found in the resume. It filters; it cannot detect a real fact attached to the wrong place.
- **Regex fallback.** If `LLM_ENABLED=false`, or the LLM is unconfigured, times out, errors, or answers malformed output, the existing regex/spaCy parser produces the result and the request still returns `200`.
- **`status`.** `completed` = the intended pipeline produced it (LLM when enabled; regex when the LLM is deliberately off). `degraded` = the LLM was wanted but failed, so a regex result was stored with a `fallback_reason`. A degraded result is **never reused**, so the next request retries the LLM.
- **Versioning and reuse.** Results are stored in [`resume_extractions`](#database-design--resume_extractions). A stored result is returned (`reused: true`) when the resume text, method, model, prompt/parser version and schema version all match and it is `completed`; otherwise a new version is created. Concurrent identical requests do the work once (per process).
- **`force: true`.** Skips reuse and always creates a new version.
- **`save_to_parsed_tables: true`.** Writes the result into the legacy tables once; if the resume was already parsed (by `POST /resumes/{id}/parse` or an earlier extraction), nothing is overwritten and `parsed_tables_skipped_reason` is `already_parsed`. Soft skills and languages have no legacy column and stay only in `data`.
- **Errors** use the usual envelope: `404` unknown resume, `422` invalid body or corrupted/encrypted/empty PDF, `500` stored file missing.

> The example values below come from the automated test suite, where the
> "LLM" is a scripted fake returning a fixed answer for a generated sample
> resume — they show the response **shape**, not live model output.

<details>
<summary>Request and a <code>200</code> response — LLM extraction (<code>extraction_method: "llm"</code>)</summary>

```bash
curl -X POST http://localhost:8000/api/v1/llm/parse-resume \
  -H "Content-Type: application/json" \
  -d '{"resume_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6", "force": false, "save_to_parsed_tables": false}'
```

```json
{
  "success": true,
  "resume_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
  "extraction_id": "9c1e7a52-4b8d-4d0e-a3a1-5f2d6b7c8e90",
  "version": 1,
  "extraction_method": "llm",
  "status": "completed",
  "fallback_reason": null,
  "model_name": "gpt-4o-mini",
  "pipeline_version": "resume-extraction-v1",
  "schema_version": 1,
  "extraction_timestamp": "2026-09-20T10:15:30Z",
  "reused": false,
  "truncated": false,
  "ungrounded_dropped": 0,
  "data": {
    "candidate_name": "John Smith",
    "email": "john.smith@example.com",
    "phone": "+1 555-123-4567",
    "location": null,
    "summary": "Experienced software engineer with a passion for backend systems.",
    "skills": [
      "Python",
      "FastAPI",
      "PostgreSQL",
      "Docker",
      "AWS",
      "React"
    ],
    "technical_skills": [
      "Python",
      "FastAPI"
    ],
    "soft_skills": [],
    "education": [
      {
        "institution": "Indian Institute of Technology",
        "degree": "B.Tech",
        "field_of_study": "Computer Science",
        "graduation_year": 2020,
        "start_date": "2016-08-01",
        "end_date": "2020-05-01",
        "grade": "8.7 CGPA"
      }
    ],
    "experience": [
      {
        "company": "Acme Corp",
        "job_title": "Software Engineer",
        "location": null,
        "start_date": "2021-01-01",
        "end_date": null,
        "is_current": true,
        "duration_text": null,
        "description": "Built and maintained backend services for the payments platform."
      }
    ],
    "projects": [
      {
        "name": "Resume Parser",
        "description": null,
        "technologies": [
          "Python",
          "spaCy",
          "PyMuPDF"
        ]
      }
    ],
    "certifications": [
      {
        "name": "AWS Certified Solutions Architect",
        "issuer": "Amazon Web Services",
        "date": "2022-01-01"
      }
    ],
    "languages": [],
    "linkedin": "linkedin.com/in/johnsmith",
    "github": "github.com/johnsmith",
    "portfolio": null
  },
  "parsed": { "...": "same result in the legacy ParsedResumeData shape (see POST /resumes/{id}/parse)" },
  "saved_to_parsed_tables": false,
  "parsed_tables_skipped_reason": null
}
```
</details>

<details>
<summary>Repeating the same request — reused result</summary>

Same `extraction_id` and `version`, no second LLM call (provenance fields shown):

```json
{
  "version": 1,
  "extraction_method": "llm",
  "status": "completed",
  "fallback_reason": null,
  "model_name": "gpt-4o-mini",
  "pipeline_version": "resume-extraction-v1",
  "reused": true,
  "ungrounded_dropped": 0
}
```
</details>

<details>
<summary>LLM failed — <code>degraded</code> regex fallback (still <code>200</code>)</summary>

Here the provider timed out, so the regex parser's result was stored (`version` 2 after a forced re-run). `data` and `parsed` are the regex parser's output in the same shapes as above (provenance fields shown):

```json
{
  "version": 2,
  "extraction_method": "regex",
  "status": "degraded",
  "fallback_reason": "llm_timeout",
  "model_name": null,
  "pipeline_version": "regex-parser-v1",
  "reused": false,
  "ungrounded_dropped": 0
}
```
</details>

<details>
<summary>LLM disabled (the default) — regex, <code>completed</code></summary>

```json
{
  "version": 3,
  "extraction_method": "regex",
  "status": "completed",
  "fallback_reason": null,
  "model_name": null,
  "pipeline_version": "regex-parser-v1",
  "reused": false,
  "ungrounded_dropped": 0
}
```
</details>

<details>
<summary>Error — unknown resume (<code>404</code>)</summary>

```json
{
  "success": false,
  "message": "Resume not found."
}
```
</details>

**Current limitations:** grounding is a filter, not a truth check; reuse
de-duplication is per process (two server processes could each create a
version); resume text longer than `LLM_MAX_INPUT_CHARS` is truncated; there is
no endpoint yet to list a resume's extraction history; the frontend has no
screen for this endpoint; the endpoint is unauthenticated like the rest of
the API.

### Backend Design Decisions

- **Layering is enforced, not just documented.** Routes only translate HTTP
  ↔ schemas and delegate to services; services hold all business logic and
  depend on repository *classes* (never the session directly); repositories
  are the only layer that imports `AsyncSession`. `app/api/deps.py` wires the
  whole `session → repository → service` graph in one place.

- **`ParserService` is pure.** It takes raw PDF bytes and returns structured
  data — no DB, no disk — so it's unit-testable with synthetic PDF bytes and
  no test database (see `test_parser_service.py`). Persistence and
  resume-lookup live in `ResumeParsingService`, the orchestrator.

- **Schemas double as cross-layer DTOs.** `ParsedResumeData` and friends are
  returned by the parser, persisted/reconstructed by the repository (via
  `from_attributes`), and serialized directly as the API response — one type
  instead of a parallel dataclass hierarchy that exists only to be converted
  back and forth.

- **`EXISTS` subqueries, not `JOIN + DISTINCT`, for search/filtering.** Each
  search field lives on a different one-to-many child table; joining several
  would multiply `Resume` rows (one row per matching child row), needing
  `DISTINCT` cleanup. A correlated `EXISTS` per condition avoids that
  entirely and lets each subquery use its own index. `is_parsed` is computed
  the same way, inline in the listing query — one query returns a full page
  plus parsed-status, never one query per resume (no N+1).

- **`minimum_experience` is computed in Python, not SQL.** Total years of
  experience is a derived value (summed date-range durations) that isn't
  expressible as one SQL expression portable across Postgres and SQLite
  without dialect-specific date arithmetic. All *other* filters are still
  applied in SQL to get a candidate set first; only the derived-value
  computation runs in Python, over that (typically small) set.

- **Rate limits are per-route decorators (slowapi), not global middleware.**
  The spec calls for limiting upload/parse specifically, not every endpoint;
  a decorator keeps that scoping explicit at the route rather than requiring
  a middleware-level allow/deny-list.

- **Request ID via `ContextVar`, not a threaded parameter.** Any log
  statement anywhere in the call stack picks up the current request's ID
  automatically (`app.core.logger`'s filter reads the `ContextVar`), instead
  of every function needing a `request_id` parameter passed through it.

- **`Settings` fails fast on insecure production config**, rather than
  silently running with development-friendly defaults (`DEBUG=True`,
  `ALLOWED_HOSTS=["*"]`) in production. A `model_validator` raises at
  startup if `ENVIRONMENT=production` but any of those are still permissive.

- **File storage is date-partitioned** (`uploads/<year>/<month>/<uuid>.pdf`)
  so no single directory accumulates an unbounded number of entries as the
  corpus grows — relevant for filesystem/backup tooling that degrades badly
  on very large directories.

- **Filenames: sanitize vs. reject.** A client-supplied filename with merely
  awkward characters (`résumé<>:.pdf`) is *sanitized* (control/reserved
  characters stripped, still succeeds); one showing clear intent to escape
  the upload directory (`../../etc/passwd`, a null byte, an absolute path)
  is *rejected outright* (400) — the file is always written under a
  generated UUID name regardless, so neither path ever risks writing outside
  `UPLOAD_DIRECTORY`.

- **The health check depends on `Depends(get_db)` like every other route**,
  rather than importing the module-level production `engine` directly —
  otherwise the test suite's DB override would be silently bypassed.

- **The full test suite runs against file-based SQLite, not `:memory:` +
  `StaticPool`.** A single shared in-memory connection can't run two
  overlapping transactions; a temp-file SQLite DB with normal connection
  pooling tolerates real concurrency, much closer to how pooled Postgres
  behaves in production.

- **The classification model loads lazily, once, behind a thread-safe
  singleton.** `MLModelService` does no I/O at construction — the
  ~2.4 MB of artifacts are unpickled on the *first* `/classify` request and
  cached in memory for the rest of the process's life. Double-checked
  locking (`app/api/deps.py`'s module-level instance + `threading.Lock`)
  means concurrent first requests block on the same load exactly once
  rather than each independently reloading the model; verified two ways —
  a 4-thread barrier unit test in `test_classification.py`, and 8
  genuinely simultaneous `/classify` requests fired at the real
  `docker compose`-built container, which all returned identical,
  correct responses.

- **Model size is a first-class selection criterion, not an afterthought.**
  `02_train_classifier.ipynb` measures each candidate model's *serialized*
  size alongside its F1 score — a Random Forest scored highest (F1 0.7999)
  but serialized to **109 MB**, over GitHub's 100 MB hard file limit; the
  notebook automatically falls back to the next-best model within a 0.01 F1
  tolerance (XGBoost, F1 0.8126, 3.4 MB) rather than shipping something that
  cannot be committed. A model that cannot be deployed is worth nothing.

- **scikit-learn/XGBoost/joblib versions are pinned to exactly what trained
  the committed artifacts** (numpy is the one deliberate exception — pinned
  to 1.26.4 for serving vs. 2.5.1 for training, forced by a spaCy/thinc
  compatibility conflict; see [ML Limitations](#ml-limitations)), and
  `MLModelService` checks the serving environment's `sklearn.__version__`
  against the version recorded in `metadata.json` at load time — logging a
  warning on a minor-version drift, or refusing to serve (503) if
  `ML_STRICT_VERSION_CHECK=True`. A pickled estimator is not guaranteed to
  behave identically across scikit-learn versions.

### Trade-offs

- **The default (regex) extraction uses no ML/LLM**, so name/company/title
  splitting and address extraction are heuristic and regex-based;
  documented limitations live as docstrings next to the relevant extractor
  (`app/services/extractors/`). The optional LLM extraction path exists to
  improve on this, at the cost of sending resume text to an external
  provider, per-request API cost and latency, and non-deterministic output
  (mitigated by schema validation, grounding and versioned storage).
- **`CSP` is intentionally not set** in `SecurityHeadersMiddleware` — this is
  a JSON API with no HTML of its own beyond Swagger UI's bundled assets, and
  a strict CSP would break those without a corresponding security benefit.
- **In-memory rate limiting** (slowapi's default storage) is single-process;
  a multi-instance deployment would need `Limiter(storage_uri="redis://...")`.
- **B-tree indexes don't meaningfully accelerate leading-wildcard
  `%value%` search.** A deployment doing heavy free-text search would add
  Postgres trigram/GIN indexes — left out here to avoid an extension
  dependency for a feature not in scope.
- **`minimum_experience` filtering is Python-side** over a SQL-narrowed
  candidate set rather than fully pushed to SQL — the right trade-off for
  portability given the dual SQLite/Postgres test-vs-production setup.
- **A known, accepted race condition:** two resumes introducing the same
  brand-new skill concurrently can race on `Skill.name`'s unique constraint;
  whichever commits second fails cleanly with a retryable 500 rather than
  corrupting data (documented in `ParsedResumeRepository._resolve_skill_ids`).
- **No authentication/authorization layer.** Every endpoint is currently
  open — the single biggest gap before a real production deployment (see
  Future Improvements).
- **The classifier's 34 classes mix two taxonomies** (24 real industries +
  10 synthetic tech roles) behind one output head — see
  [ML Limitations](#ml-limitations) for what this means in practice and why
  it's the biggest caveat on the AI feature specifically.
- **Matching is TF-IDF + cosine similarity, not embeddings.** `POST
  /resumes/match` (see [Frontend](#frontend)'s Candidate Ranking section)
  vectorizes text with the classifier's own TF-IDF vectorizer and ranks by
  cosine similarity — fully local, with no external AI API, but
  purely lexical: a resume that says "Postgres" won't match a JD that says
  "PostgreSQL" unless the shared n-grams happen to overlap. No semantic
  understanding is involved.
- **Matching reuses the classifier's vectorizer, not a matching-specific one.**
  An earlier version fit a brand-new `TfidfVectorizer` on `[job description,
  *every resume's text]` on every request — it adapted perfectly to whatever
  was being compared, but two vectors are only comparable if they share a
  vocabulary, which made persisting them impossible. Reusing the already-loaded
  classifier vectorizer (fixed, ~8,000 terms, learned from resume text for
  role classification) makes every resume's vector comparable across
  requests — at the cost of a JD term outside that vocabulary contributing
  nothing to a score, and no separate retraining story for matching itself.
- **Extracted text and TF-IDF vectors are cached** (`resumes.extracted_text`,
  `resumes.resume_vector`), not recomputed on every request — see
  [ML Limitations](#ml-limitations) for the measured before/after.

### Future Improvements

- Add an authentication/authorization layer — the most important gap.
- Persist a materialized `total_experience_years` column (updated at parse
  time) to make `minimum_experience` filtering fully SQL-side at any scale.
- Move rate-limit storage to Redis for multi-instance deployments.
- Add Postgres trigram (`pg_trgm`) indexes for substring search at scale.
- OpenTelemetry tracing, correlated via the existing request ID.
- Signed, expiring download URLs instead of an unauthenticated download
  endpoint, if this service is ever exposed beyond a trusted internal network.
- Label a batch of **real** tech-role resumes and retrain — the single
  highest-value change for the AI feature (see [ML Limitations](#ml-limitations)).
- Split the industry and tech-role taxonomies into two models behind a
  routing step, removing the "real industry resume confidently assigned a
  tech role" failure mode.
- Calibrate confidence scores (`CalibratedClassifierCV`) if any consumer
  ever needs to threshold on them rather than just rank by them.
- Move matching from TF-IDF to sentence embeddings for semantic (not just
  lexical) similarity, once a heavier model dependency is acceptable.
- Swap brute-force cosine similarity for an approximate-nearest-neighbor
  index (e.g. `pgvector` with HNSW) once the corpus is large enough that
  scanning every stored vector in Python stops being cheap — not yet
  needed: matching against 1,000 precomputed vectors already measures at
  ~86ms end to end (see [ML Limitations](#ml-limitations)), so an index
  would add real operational complexity for a gain that isn't measurable
  yet at this scale.

---

# Machine Learning Pipeline

An offline pipeline (`backend/ml/`) that produces the model
`MLModelService` loads at runtime. **Training never happens inside the
API** — the pipeline runs in Jupyter notebooks, on a developer's machine or
CI, and commits its output (`backend/ml/artifacts/`, ~2.4 MB) to the repo.
The FastAPI app only ever *reads* those artifacts.

```
EDA  →  Cleaning  →  Feature Engineering  →  Model Comparison  →  Tuning
  →  Evaluation  →  Artifact Export  →  FastAPI (MLModelService, read-only)
```

### Why classical ML, not an LLM

This classifier was deliberately built as classical ML, with no LLM or
external AI API — the optional LLM extraction layer is separate and never
touches it. Role classification is a bounded, well-defined multi-class
problem, which is exactly what TF-IDF + a gradient-boosted tree is good at: no hosted-API cost or latency per resume, no resume text ever
leaves the process, and the resulting model is ~2.4 MB versus gigabytes for
even a small open-weights LLM.

### Data sources

| Source | Rows | Classes | Labeling |
|---|---|---|---|
| **Real corpus** (`archive/Resume/Resume.csv`, not committed — see below) | 2,484 | 24 broad **industries** (`ACCOUNTANT`, `AVIATION`, `BANKING`, `INFORMATION-TECHNOLOGY`, ...) | Genuine, human-written resumes |
| **Synthetic corpus** (generated by `01_build_dataset.ipynb`) | 1,150 (115 × 10 roles) | 10 **tech roles** (`DATA-ENGINEER`, `BACKEND-DEVELOPER`, `FRONTEND-DEVELOPER`, `FULLSTACK-DEVELOPER`, `ML-ENGINEER`, `DATA-SCIENTIST`, `DEVOPS-ENGINEER`, `MOBILE-DEVELOPER`, `QA-ENGINEER`, `CYBERSECURITY-ENGINEER`) | Template-generated |
| **Merged** (`ml/data/merged_resumes.csv`, gitignored — regenerated by `01_*`, seed 42) | 3,634 | 34 | — |

**Why synthetic data exists at all:** the real corpus has *no* tech-role
labels — nothing in it distinguishes a Data Engineer resume from a Backend
Developer one — so there is no way to train that distinction without
either sourcing a labeled tech-resume dataset (none was available) or
generating one. `01_build_dataset.ipynb`'s generator does three things to
keep the synthetic data from being a trivial shortcut for the model:
mirrors the real corpus's section layout and word-count distribution
(generated mean 794 words vs. real corpus mean 811 — a 2.6% gap, verified
in the notebook), deliberately blends ~30% of resumes with an adjacent
role's vocabulary (a "Backend Developer" listing Docker and SQL is
realistic), and randomizes section order, date formats, bullet markers,
and company/university/city pools so there's no fixed template to key on.

**`archive/` is not part of the repository** (859 PDFs + a 66 MB CSV — the
wrong thing to put in git, and reproducible from its original Kaggle
source). `.gitignore` excludes it and the regenerated `ml/data/`; only the
two notebooks and the final `ml/artifacts/` are committed.

### Notebooks

| Notebook | Does |
|---|---|
| `01_build_dataset.ipynb` | Generates the synthetic corpus, loads the real corpus, merges, exports `ml/data/merged_resumes.csv` — deliberately **unfiltered**, so `02_*`'s EDA can find real problems rather than have them pre-cleaned away |
| `02_train_classifier.ipynb` | EDA → cleaning → feature engineering → 5-model comparison → hyperparameter tuning → evaluation → artifact export → reload-and-predict verification |
| `ai-resume-screening-system.ipynb` | Reference notebook (not this project's pipeline) — an independently-built industry-only classifier used as the baseline this pipeline is compared against (XGBoost, 77.87% accuracy) |

Run them:

```bash
cd backend
pip install -r requirements.txt -r ml/requirements.txt
python -m ipykernel install --user --name resume-venv --display-name "Python 3 (resume backend venv)"
python -m nbconvert --to notebook --execute --inplace ml/01_build_dataset.ipynb --ExecutePreprocessor.kernel_name=resume-venv
python -m nbconvert --to notebook --execute --inplace ml/02_train_classifier.ipynb --ExecutePreprocessor.kernel_name=resume-venv
```

(`python -m nbconvert ...` is the form actually exercised to verify
reproducibility below; `jupyter nbconvert ...` is equivalent if you have
the full `jupyter` CLI on `PATH`. Opening the notebooks in VS Code/JupyterLab
and running all cells interactively works identically.)

**Reproducibility, verified, not assumed:** every random draw in both
notebooks is seeded (`RANDOM_STATE = 42`). Re-executing `01_*` end to end
and diffing against the committed notebook showed **zero** differences
outside Jupyter's own per-run execution timestamps — every generated
resume, every row, byte-for-byte identical.

### EDA and cleaning (summarized from `02_train_classifier.ipynb` §1-2)

- **Missing values:** 1 blank `Resume_str` row found and dropped.
- **Duplicates:** exact-text duplicates checked and dropped *before* the
  train/test split — a duplicate landing in both splits would let the model
  "predict" a resume it already memorized, inflating the score without
  generalizing.
- **Class imbalance:** 5.5× between the largest class (`BUSINESS-DEVELOPMENT`,
  120) and the smallest (`BPO`, 22) — addressed with `class_weight="balanced"`
  and by judging results on **macro** metrics (every class counted equally),
  not accuracy alone, which a majority-class-biased model can game.
- **Outliers:** an IQR fence on word count (with a 30-word hard floor) —
  412 rows dropped as either scraping artifacts (near-empty) or several
  documents concatenated (implausibly long).
- **Text normalization:** lowercase, URLs/emails stripped, punctuation
  removed — deliberately *keeping* `+`, `#`, `.`, `/` so `c++`, `c#`,
  `node.js`, `ci/cd` survive intact; stripping them (as the reference
  notebook does) collapses exactly the tokens that most distinguish one
  technical role from another.
- **Train/test split:** stratified, split **before** any transformer is
  fitted — `TfidfVectorizer` is fit on the training split only, so no test
  document's vocabulary statistics leak into training (the single most
  common silent leak in text-classification notebooks).

### Feature engineering

TF-IDF (unigrams + bigrams, 8,000 features, `sublinear_tf`) is the shipped
feature set. The notebook also engineers 13 domain features (skill/
language/framework/cloud-tool counts, keyword density, ordinal education
level, years of experience, certification/project mention counts, GitHub
presence) and runs a head-to-head comparison — TF-IDF alone scored within
0.005 F1 of TF-IDF + engineered features, below the notebook's own
"worth the added serving complexity" threshold, so **only TF-IDF ships**.
Rebuilding those 13 features at inference time would be additional code and
a second thing that can silently drift out of sync with training, for a
gain judged not worth it — see `USE_ENGINEERED`/`SELECTED_FEATURE_SET` in
the notebook for the actual numbers.

### Model comparison and selection

Five families compared on identical TF-IDF features (`class_weight="balanced"`
where supported):

| Model | Accuracy | Macro F1 | Serialized size |
|---|---|---|---|
| Naive Bayes | 0.7096 | 0.6084 | 4.4 MB |
| Logistic Regression | 0.7686 | 0.7136 | 2.2 MB |
| Linear SVM | 0.8245 | 0.7743 | 2.2 MB |
| Random Forest | 0.8509 | 0.7999 | **109 MB** |
| **XGBoost** | **0.8602** | **0.8126** | **3.4 MB** |

Random Forest scored highest before tuning but serializes to 109 MB —
over GitHub's 100 MB hard file limit. Rather than special-case that
manually, the notebook checks serialized size for every candidate and
picks the best model **within a deployability ceiling**, falling back to
the next-best (XGBoost) since the F1 gap was small. After tuning
(`GridSearchCV`, `max_depth`/`learning_rate`), **XGBoost (balanced, tuned)**
remained best and was exported.

### Final evaluation (`ml/artifacts/metadata.json`)

| Metric | Value |
|---|---|
| Accuracy | **0.8540** |
| Precision (macro) | 0.8180 |
| Recall (macro) | 0.8093 |
| **F1 (macro)** | **0.8057** |
| F1 (weighted) | 0.8470 |
| 3-fold CV F1 (macro) | 0.7639 ± 0.0052 |
| Dataset (after cleaning) | 3,219 rows → 2,575 train / 644 test |
| Classes | 34 |
| Features | 8,000 (TF-IDF, 1-2 grams) |

**The honest number is the real-only breakdown, not the headline above:**

| Split | Accuracy |
|---|---|
| Real resumes only (24 industry classes) | **0.7729** |
| Synthetic resumes only (10 tech-role classes) | **1.0000** |
| Reference notebook (industry-only, untuned XGBoost) | 0.7787 |

Synthetic-only accuracy hitting **100%** is expected, not a triumph — see
[ML Limitations](#ml-limitations). More importantly: **real-only accuracy
(77.3%) is essentially tied with — and by a hair *below* — the untuned
reference notebook's 77.9% on the same 24 real classes**, even though this
pipeline's task is objectively harder (34 competing classes instead of 24).
That is reported here rather than hidden behind the flattering 85.4%
headline; see the confusion matrix and per-class report in
`02_train_classifier.ipynb` §7 for exactly where it struggles (`BPO`, with
only 22 training examples, scores F1 ≈ 0 — the imbalance the class-weighting
above only partially compensates for).

### Serving

`ml/artifacts/serving_features.py` holds the canonical `clean_resume()`
text-normalization function training used; `app/services/ml_model_service.py`
duplicates it (rather than importing it) specifically to avoid pulling
pandas into the API runtime for four regexes — `serving_contract.json`
(golden input/output pairs) plus a dedicated test
(`test_clean_text_matches_training_contract`) guarantee the duplicate can't
silently drift from the original.

### ML Limitations

- **Two different taxonomies share one 34-class model.** A real industry
  resume (e.g. a nurse's) can be confidently classified into a tech role,
  because nothing in the model's training forces it to recognize "this
  doesn't look like either taxonomy." There is no reject/unknown option.
- **Synthetic-class metrics are an upper bound, not a production
  guarantee.** 100% synthetic-only accuracy reflects that template-generated
  text is more separable than real human writing, not that the model would
  be perfect on real Data Engineer resumes it has never seen — there are
  currently zero *real* tech-role resumes anywhere in the training data.
- **Real-class accuracy (77.3%) is not better than a simpler untuned
  baseline (77.9%)** on the same 24 classes — the extra 10 synthetic
  classes make the overall problem harder without improving performance on
  the classes that matter most for validation against a real dataset.
- **Confidence scores are relative, not calibrated probabilities.** They
  sum to 1 across all 34 classes and reliably *rank* predictions, but a
  33% score does not mean "33% likely correct" in any statistical sense —
  scores for a resume near a genuine class boundary can be as low as 8-12%
  even for the correct top prediction (see the classifier response example
  above).
- **Class imbalance remains** even after weighting — `BPO` (22 training
  examples) is effectively never predicted correctly.
- **Model-version dependency.** The artifacts were pickled with
  scikit-learn 1.5.2 / xgboost 3.4.0 / numpy **2.5.1** (recorded in
  `metadata.json`); `MLModelService` checks the serving `sklearn` version
  against that recording at load time and logs a warning (or refuses to
  serve, if `ML_STRICT_VERSION_CHECK=True`) on a mismatch, because a
  pickled estimator's behavior across scikit-learn versions is not
  guaranteed. **`backend/requirements.txt` pins numpy to 1.26.4 at serving
  time — a deliberate downgrade from what training used**, forced by an
  unrelated conflict: spaCy's compiled `thinc` backend requires
  `numpy<2.0.0` and crashes at import (a numpy C-ABI mismatch) under
  numpy 2.x, which broke `docker compose build`'s spaCy-model-download step
  outright. The downgrade was verified empirically — the committed
  artifacts load and predict identically under numpy 1.26.4 — but the
  version-check code only compares `sklearn_version`, not `numpy_version`;
  a *hypothetical* future numpy change that broke unpickling specifically
  would not be caught by that guard.
- **Dataset size is modest** (3,219 rows across 34 classes after cleaning —
  under 100 examples per class on average) by modern ML standards; more
  data, especially real tech-role resumes, is the clearest path to a
  materially better model (see Future Improvements above).

### Matching performance — measured, not estimated

`POST /resumes/match` originally fit a fresh `TfidfVectorizer` on every
request over `[job description, *every resume's text]`, re-reading and
re-extracting every resume's PDF from disk every single time. Benchmarked
end to end against 1,000 resumes (`build_pdf`-generated fixtures, the real
committed classifier artifacts, real PyMuPDF extraction — nothing mocked),
across three separate trials to get a stable read rather than one lucky or
unlucky run:

| Path | Median (3 trials) | Range observed |
|---|---|---|
| **Original design** (sequential extract, fit-fresh TF-IDF, every request) | **6.1s** | 5.4s – 32.3s |
| **New design, cold** (nothing cached yet — first `/match` ever) | **6.6s** | 6.2s – 6.8s |
| **New design, warm** (every resume already has a cached vector) | **86ms** | 66ms – 147ms |

Two honest findings here, not one flattering headline number:

**1. The win is entirely from caching, not from concurrency.** The cold
path (`ResumeMatchingService._get_vectors`, `asyncio.gather` over every
resume's extract-and-vectorize) is *not* reliably faster than the original
sequential design — sometimes marginally faster, sometimes marginally
slower. The reason: extraction and vectorization are both CPU-bound, and
dispatching CPU-bound work through `asyncio.to_thread` doesn't give real
parallelism in CPython — every thread still contends for the single GIL,
so N threads doing CPU work finish in roughly the same total time as one
thread doing it sequentially, just with added dispatch overhead. The
`asyncio.gather` phase exists so *disk I/O* doesn't serialize a request
worse than it has to, not because it makes the CPU-bound extraction/
vectorization itself faster — that distinction matters and is worth being
honest about rather than claiming a parallelism win that isn't real.

**2. The warm path is the actual result, and it's a large, reliable one.**
Once `Resume.extracted_text` and `Resume.resume_vector` are populated (see
`resume_text_cache.py` / `ResumeMatchingService._compute_vector`), a
`/match` request against 1,000 resumes does no PDF work at all — it
vectorizes the one new job description and runs `cosine_similarity`
against 1,000 already-computed float32 arrays. **~70x faster than the
median original-design run** (and 200x+ against the worst cold-OS-disk-cache
run observed) — the highest-leverage fix available, because it eliminates
the work entirely instead of merely speeding it up. Confirmed end to end
against a real Postgres instance too: `resume_vector` persists as exactly
`8,000 × 4 bytes = 32,000` bytes per resume (float32, matching the
vectorizer's dimensionality), and a resume classified then matched, or
matched then classified, only ever pays for text extraction once — see
`test_match_and_classify_share_the_same_text_cache`.

Two more things worth being explicit about, since both are deliberate
trade-offs rather than free wins:
- **This is what forced reusing the classifier's vectorizer instead of
  fitting fresh per request** (see [Trade-offs](#trade-offs)) — vectors are
  only comparable, and therefore only cacheable, if they share a fixed
  vocabulary.
- **Extraction failures are not cached.** A resume whose PDF fails to
  extract (corrupted/encrypted/empty) is retried on the next request rather
  than remembered as permanently broken — deliberately, since that failure
  mode is rare and a failing PDF-open is already cheap to retry, so the
  added bookkeeping wasn't worth it.

---

# Frontend

A React.js (JavaScript, no TypeScript) frontend that consumes the backend's
REST API only — nothing here modifies or duplicates backend logic.

### Tech Stack

React 18 · Vite · React Router DOM · Axios · Tailwind CSS · React Hook Form ·
React Icons. Global state (toast notifications) uses the Context API — no
Redux, per the project's stated constraints. Testing: Vitest + React Testing
Library.

### Installation

```bash
cd frontend
npm install
cp .env.example .env   # adjust VITE_API_BASE_URL if the backend isn't on localhost:8000
npm run dev
```

The app runs at `http://localhost:5173` and expects the backend at
`http://localhost:8000/api/v1` by default (see `frontend/.env.example`).

```bash
npm run build     # production build -> dist/
npm run preview   # serve the production build locally
npm run lint      # ESLint
npm test          # Vitest — 54 tests, run once
npm run test:watch  # Vitest in watch mode
```

### Folder Structure

```
frontend/
├── src/
│   ├── components/       # Reusable, presentation-focused pieces
│   │   ├── Navbar.jsx / Sidebar.jsx / Footer.jsx
│   │   ├── StatCard.jsx / Pagination.jsx / SearchBar.jsx / FilterPanel.jsx
│   │   ├── ResumeTable.jsx        # incl. on-demand AI Role column + Classify action
│   │   ├── ClassificationPanel.jsx # predicted role, confidence bar, top-K list, loading/error states
│   │   ├── SkillBadge.jsx / StatusBadge.jsx
│   │   ├── EducationCard.jsx / ExperienceCard.jsx / ProjectCard.jsx / CertificationCard.jsx
│   │   ├── SocialLinks.jsx
│   │   ├── UploadCard.jsx        # drag & drop upload with progress
│   │   ├── LoadingSpinner.jsx / Skeleton.jsx / EmptyState.jsx
│   │   ├── ConfirmModal.jsx
│   │   └── Toast.jsx / ToastContainer.jsx
│   ├── pages/             # One component per route
│   │   ├── Dashboard.jsx
│   │   ├── UploadResume.jsx
│   │   ├── ResumeList.jsx
│   │   ├── ResumeDetails.jsx      # parsed data + AI Role Classification panel
│   │   ├── SearchPage.jsx
│   │   ├── CandidateRanking.jsx   # paste a JD, rank every resume via POST /resumes/match
│   │   └── NotFound.jsx
│   ├── layouts/
│   │   └── MainLayout.jsx  # sticky Navbar + Sidebar + Footer around <Outlet />
│   ├── services/
│   │   ├── api.js                    # Axios instance: base URL, timeout, error normalization
│   │   ├── resumeService.js          # one function per backend resume endpoint
│   │   ├── classificationService.js  # POST /resumes/{id}/classify?top_k=
│   │   └── matchingService.js        # POST /resumes/match
│   ├── hooks/
│   │   ├── useDebounce.js         # debounced search inputs
│   │   ├── useResumes.js          # shared paginated-fetch state for List/Search pages
│   │   ├── useClassification.js   # manual-trigger classify state (loading/result/error)
│   │   └── useToast.js            # access to the global toast context
│   ├── context/
│   │   ├── toastCore.js     # the raw Context object
│   │   └── ToastContext.jsx # ToastProvider (the one place global state is used)
│   ├── types/
│   │   └── classification.js  # JSDoc typedefs mirroring backend/app/schemas/classification.py
│   ├── utils/
│   │   ├── constants.js
│   │   ├── formatDate.js
│   │   ├── formatFileSize.js
│   │   └── formatRole.js    # humanizes model labels (DATA-ENGINEER -> Data Engineer), confidence %
│   ├── test/                # Vitest + Testing Library — 54 tests
│   ├── assets/
│   ├── App.jsx              # route table
│   └── main.jsx              # entrypoint: BrowserRouter + ToastProvider + App
├── index.html
├── vite.config.js            # incl. Vitest config (jsdom environment)
├── tailwind.config.js / postcss.config.js
├── .env.example
└── package.json
```

### Routing

| Path | Page |
|------|------|
| `/` | Dashboard — totals, top skills, recent uploads |
| `/upload` | Drag-and-drop PDF upload |
| `/resumes` | Paginated list — search, filter, sort, parse/view/download/delete |
| `/resumes/:id` | Full parsed details — personal info, skills, education, experience, projects, certifications, social links, **AI role classification** |
| `/search` | Multi-field search (name, skill, company, degree, college, email) |
| `/candidate-ranking` | Paste a job description, rank every uploaded resume by TF-IDF cosine similarity |

### API Configuration

`src/services/api.js` creates one shared Axios instance:

- **Base URL** comes from `VITE_API_BASE_URL` (`.env`), defaulting to
  `http://localhost:8000/api/v1`.
- **Response interceptor** normalizes every failure — a network error, a
  timeout, or a backend `{"success": false, "message": "..."}` error body —
  into a single `{ status, message }` shape, so no component needs to know
  which case it's in before showing a message.

`src/services/resumeService.js` wraps every endpoint the backend exposes
(upload, list, search, statistics, parse, get parsed data, get details,
download, get one, delete) as a single function each — pages never call
`axios`/`api` directly. `classificationService.js` wraps `/classify`
separately, since it's backed by a different subsystem with its own
failure mode (503 when the model is unavailable) that no other endpoint
can return. `matchingService.js` wraps `/match` the same way — its own
subsystem, its own request shape (a JSON body, not query params).

### AI Classification UI

`ClassificationPanel` (used on both the resume details page and, inline,
from each row of the resume list) shows **only real model output** — no
placeholder or invented numbers anywhere:

- **On demand, not automatic.** Classification runs a model over the
  resume's full text, so `useClassification` triggers it on a button click,
  not on page load — and works whether or not the resume has been parsed
  yet, since the classifier reads the PDF's extracted text directly.
- **Confidence bars are sized to the real score.** An 8% top prediction
  renders as an 8%-wide bar, not rescaled to look like a full/confident
  result — with a caption explaining that 34-class relative scores
  naturally run lower than a yes/no confidence would.
- **Labels are humanized for display only.** `formatRoleLabel` turns the
  model's `DATA-ENGINEER` into "Data Engineer" purely in the UI layer; the
  API response itself is never rewritten.
- **Three states, always shown correctly:** `Analyzing resume…` while the
  request is in flight, the real prediction + top-K list on success, or
  `Unable to classify this resume. Please try again.` (with a retry button)
  on failure — the backend's own error message surfaces (e.g. the 503
  wording), never a raw stack trace.

### Candidate Ranking (job-description matching)

Paste a job description into `/candidate-ranking` and every uploaded resume
is ranked against it via `POST /resumes/match` — real TF-IDF + cosine
similarity scores (see [Machine Learning Pipeline](#machine-learning-pipeline)'s
matching trade-offs), never estimated or invented client-side:

- **Real scores, real bars.** Each row's match-score bar is sized to the
  actual cosine similarity returned by the backend, matching
  `ClassificationPanel`'s "never rescale a real number to look better"
  rule.
- **A resume that couldn't be scored (unreadable/corrupted PDF) is simply
  absent from the results** — never shown with an invented 0%, which would
  misrepresent "couldn't evaluate" as "evaluated and irrelevant."
- **Client-side length validation only mirrors the backend's** 20-character
  minimum for immediate feedback (disables the submit button); the backend
  remains the source of truth and still validates independently.
- Loading / error / empty states follow the same pattern as the rest of the
  app: `Unable to rank resumes.` with the backend's own message on failure,
  a dedicated empty state when zero resumes could be scored, and no fake
  ranking is ever displayed on any path.

### Frontend Design Notes

- **No Redux, minimal Context.** Only toast notifications use the Context
  API (`ToastContext`) — they're the one piece of state genuinely needed
  from arbitrarily deep components (an upload success, a delete confirmation,
  a parse error inside a table row) without prop-drilling. Everything else
  (pagination, filters, search text, modal open/close state) is local
  `useState` in the page that owns it.
- **`useResumes` is shared, not duplicated,** between the Resume List and
  Search pages — both endpoints return the identical
  `{ page, page_size, total, items }` envelope, so one hook covers both.
- **Download navigates directly to the backend's download URL** (via a
  temporary `<a>` tag) rather than fetching the PDF through Axios and
  building a blob URL — the backend already sets `Content-Disposition` on
  that response, so the browser handles the "Save As" behavior for free.
- **Client-side PDF/size validation in `UploadCard`** mirrors the backend's
  rules (PDF only, 10MB max) purely for immediate feedback — the backend's
  validation remains the actual source of truth.

### Testing

```bash
cd frontend
npm install
npm test
```

**54 tests** (Vitest + React Testing Library), focused on user-visible
behavior rather than implementation details:

| File | Covers |
|------|--------|
| `UploadCard.test.jsx` | Valid PDF upload, non-PDF rejection, oversized-file rejection, upload failure + retry, success link to the new resume |
| `ClassificationPanel.test.jsx` | Idle/loading/error/success states, real confidence rendering, sorted top-K, retry and re-run actions |
| `classificationService.test.js` | Correct endpoint/params, response unwrapping, error propagation |
| `ResumeDetails.test.jsx` | Parsed-data rendering across every section, empty-section messages, loading/error states, on-demand (not automatic) classification, classification works pre-parse |
| `ResumeList.test.jsx` | List rendering, empty/error states, debounced search, on-demand classification in the table, delete flow |
| `CandidateRanking.test.jsx` | Submit gating on minimum length, real ranked results rendered sorted, resume links, empty state, error state, loading state — no fake ranking on any path |
| `matchingService.test.js` | Correct endpoint/request shape, response unwrapping, error propagation |
| `formatRole.test.js` | Label humanization, confidence-percentage formatting, missing-value fallbacks |

Every network call is mocked at the service-module boundary
(`vi.mock("../services/...")`) — components are tested against realistic
API response shapes (mirroring the backend's actual schemas), never against
invented data.

---

## Roadmap

The LLM/RAG upgrade is delivered in phases; the plan and design live in
[docs/LLM_RAG_ARCHITECTURE.md](docs/LLM_RAG_ARCHITECTURE.md).

**Completed**

- [x] Resume upload, PDF text extraction and regex/spaCy parsing
- [x] ML role classification (XGBoost, 34 classes)
- [x] Resume matching against a job description (TF-IDF cosine similarity)
- [x] LLM foundation (LLM upgrade Phase 1): provider abstraction, HTTPX/OpenAI client, retries and timeouts, schema validation, prompt-injection hygiene
- [x] LLM-based structured extraction (Phase 2): `POST /api/v1/llm/parse-resume`, grounding checks
- [x] Regex fallback when the LLM is disabled or fails
- [x] Versioned extraction storage (`resume_extractions`) with reuse and forced reprocessing
- [x] RAG (Phase 4): `/rag/retrieve` and `/rag/ask` — thresholded, filtered retrieval, context budget, grounded answers with validated source references
- [x] Embeddings and pgvector (Phase 3): chunking, `embedding_chunks`, versioned embedding storage and caching, cosine search with metadata filters

**Planned (not implemented)**

- [ ] **Phase 5** — Semantic candidate matching
- [ ] **Phase 6** — Frontend AI features and recruitment chatbot
- [ ] **Phase 7** — Authentication and multi-tenant authorization (behind an `AUTH_ENABLED` flag; today every endpoint is open)
- [ ] Remaining production hardening and documentation (`docs/LLM_SETUP.md`, `RAG_PIPELINE.md`, `API_DOCUMENTATION.md`, `DATABASE_DESIGN.md`, `TESTING.md`)

---

## License

[MIT](LICENSE)

## Git Commit Messages

Each phase of this project was committed separately (`git log --oneline --reverse`):

```
Initial commit
feat: implement resume retrieval search and management APIs
docs: document resume management APIs with curl examples
chore: production hardening, documentation and deployment improvements
refactor: final code review and production polish
feat: build professional React.js frontend for resume parsing service
fix: prevent startup crash from ALLOWED_HOSTS/ALLOWED_ORIGINS env parsing
fix: resolve poor resume-parsing extraction quality
feat(ml): train and export resume classification model
feat(api): integrate resume classification service
feat(frontend): add AI resume screening interface
release: finalize AI resume screening application
```
