# Database Design

PostgreSQL 16 (SQLite in the automated tests), SQLAlchemy 2.0 async, Alembic. Only the implemented schema is described.

## Tables

| Table | Purpose |
|---|---|
| `resumes` | Uploaded PDF metadata. Lazy caches: `extracted_text`, `resume_vector` (**TF-IDF** float32 bytes used by classification/matching - not an embedding). |
| `personal_info`, `social_profiles`, `education`, `experience`, `skills`, `resume_skills`, `certifications`, `projects` | Legacy parsed data, FK to `resumes.id` `ON DELETE CASCADE`. |
| `resume_extractions` | Versioned LLM/regex extraction results (append-only, `(resume_id, version)` unique). |
| `embedding_chunks` | Resume chunks and their pgvector embeddings (Phase 3). |

## `embedding_chunks`

| Column | Type | Notes |
|---|---|---|
| `id` | uuid PK | |
| `resume_id` | uuid FK -> `resumes.id` | `ON DELETE CASCADE`, indexed |
| `chunk_index` | int | Position within the resume; unique with `resume_id` |
| `section` | varchar(32) | `summary`, `skills`, `education`, `experience`, `projects`, `certifications`, `other` |
| `chunk_text` | text | Exactly the text embedded (contact details redacted) |
| `embedding` | `vector(1536)` | pgvector on PostgreSQL; JSON text on SQLite (tests only) |
| `embedding_model` | varchar(100) | Model that produced the vector |
| `embedding_dimension` | int | Recorded alongside the model |
| `content_hash` | varchar(64) | sha256 of `chunk_text`; unique with `resume_id` (duplicate guard) |
| `source_hash` | varchar(64) | sha256 of the resume text the chunks came from |
| `chunking_version` | varchar(64) | Algorithm + size + overlap |
| `metadata` | jsonb (JSON on SQLite) | Section position, character count, redaction counts |
| `created_at`, `updated_at` | timestamptz | |

Indexes and constraints

- `uq_embedding_chunks_resume_index (resume_id, chunk_index)`, `uq_embedding_chunks_resume_hash (resume_id, content_hash)`
- `ix_embedding_chunks_resume_id`, `ix_embedding_chunks_resume_section (resume_id, section)` - metadata filtering
- `ix_embedding_chunks_cache (content_hash, embedding_model, embedding_dimension)` - embedding reuse
- `ix_embedding_chunks_embedding_hnsw` - `USING hnsw (embedding vector_cosine_ops)`, PostgreSQL only; serves `<=>`

Phase 4 (RAG) adds no table or migration: it only reads this table (filtering by `resume_id`, `section`, `embedding_model`, `embedding_dimension`).

Rows for a resume are replaced as a set in one transaction. They are derived data: deleting them loses nothing that cannot be regenerated.

## Migrations

| Revision | Adds |
|---|---|
| `202608040001` | `resumes` |
| `202608040002` | parsed-resume tables |
| `202608040003` | query indexes |
| `202609100001` | `resumes.extracted_text`, `resumes.resume_vector` |
| `202609200001` | `resume_extractions` |
| `202610010001` | `CREATE EXTENSION vector` (PostgreSQL only), `embedding_chunks`, HNSW index |

`202610010001` is additive. Its downgrade drops only `embedding_chunks` and its indexes; it does **not** drop the `vector`
extension, which is database-wide state other objects might use. Requires a PostgreSQL server that provides pgvector
(for example `pgvector/pgvector:pg16`); on a server without it the upgrade fails at `CREATE EXTENSION` with PostgreSQL's
"extension \"vector\" is not available" error and nothing is changed.

Known pre-existing issue: `alembic check` reports drift on the `personal_info` and `skills` unique constraints/indexes.
It predates Phase 3 and is not related to these tables.
