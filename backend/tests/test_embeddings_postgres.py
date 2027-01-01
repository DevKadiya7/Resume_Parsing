"""PostgreSQL + pgvector integration tests for Phase 3.

These run against a REAL PostgreSQL server with the pgvector extension - the
isolated test container from `docker-compose.pgvector-test.yml`
(127.0.0.1:5433). They never use SQLite. If the server is not reachable the
whole module is SKIPPED (visible in the pytest summary), never passed.

Each module run creates its own throwaway database on that server, migrates
it with Alembic, and drops it afterwards. The development database and any
other database on the server are not touched.

    docker compose -f docker-compose.pgvector-test.yml up -d --wait
    pytest tests/test_embeddings_postgres.py -rs

Override the server with PGVECTOR_TEST_URL (an asyncpg SQLAlchemy URL).
"""

import asyncio
import math
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncGenerator
from pathlib import Path

import asyncpg
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.api.deps import get_llm_service, reset_query_embedding_cache
from app.core.config import Settings, get_settings
from app.db.database import get_db
from app.main import app
from app.models.embedding_chunk import EmbeddingChunk
from app.models.resume import Resume
from app.repositories.embedding_chunk_repository import EmbeddingChunkRepository
from app.services.llm.llm_exceptions import EmbeddingConflictError
from app.services.llm.llm_service import LLMService
from tests.fixtures.fake_llm import FakeLLMProvider
from tests.fixtures.pdf_builder import FULL_RESUME_TEXT, build_pdf

BACKEND_DIR = Path(__file__).resolve().parent.parent
ADMIN_URL = os.environ.get(
    "PGVECTOR_TEST_URL",
    "postgresql+asyncpg://resume_test:resume_test_password@127.0.0.1:5433/resume_test",
)
DIM = 1536


def _run(coro, timeout: float = 60):
    # A hard timeout so an unresponsive server fails the test instead of hanging the suite.
    return asyncio.run(asyncio.wait_for(coro, timeout))


async def _admin_execute(sql: str) -> None:
    url = make_url(ADMIN_URL)
    conn = await asyncpg.connect(
        user=url.username,
        password=url.password,
        host=url.host,
        port=url.port,
        database=url.database,
        timeout=3,
    )
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


def _server_available() -> str | None:
    """Return None if usable, else the reason it is not."""
    try:
        _run(_admin_execute("SELECT 1"))
        _run(_admin_execute("CREATE EXTENSION IF NOT EXISTS vector"))
    except Exception as exc:  # noqa: BLE001 - any failure means "cannot run"
        return f"PostgreSQL with pgvector not reachable at {ADMIN_URL.split('@')[-1]}: {exc!r}"
    return None


_SKIP_REASON = _server_available()
pytestmark = pytest.mark.skipif(_SKIP_REASON is not None, reason=_SKIP_REASON or "")


def _alembic(database_url: str, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "DATABASE_URL": database_url}
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        timeout=120,
    )


def _url_for(database: str) -> str:
    return make_url(ADMIN_URL).set(database=database).render_as_string(hide_password=False)


class TempDatabase:
    def __init__(self) -> None:
        self.name = f"resume_it_{uuid.uuid4().hex[:12]}"
        self.url = _url_for(self.name)

    def __enter__(self) -> "TempDatabase":
        _run(_admin_execute(f'CREATE DATABASE "{self.name}"'))
        return self

    def __exit__(self, *exc) -> None:
        _run(_admin_execute(f'DROP DATABASE IF EXISTS "{self.name}" WITH (FORCE)'))


@pytest.fixture(scope="module")
def migrated_db():
    with TempDatabase() as db:
        result = _alembic(db.url, "upgrade", "head")
        assert result.returncode == 0, result.stderr
        yield db


@pytest_asyncio.fixture
async def engine(migrated_db):
    eng = create_async_engine(migrated_db.url, poolclass=NullPool, connect_args={"timeout": 15})
    async with eng.begin() as conn:
        await conn.execute(text("TRUNCATE resumes CASCADE"))
    yield eng
    await eng.dispose()


@pytest_asyncio.fixture
async def session(engine) -> AsyncGenerator[AsyncSession, None]:
    async with async_sessionmaker(engine, expire_on_commit=False)() as s:
        yield s


async def make_resume(session: AsyncSession, text_value: str = "x") -> uuid.UUID:
    resume = Resume(
        original_filename="r.pdf",
        stored_filename=f"{uuid.uuid4().hex}.pdf",
        storage_path="unused",
        file_size=1,
        content_type="application/pdf",
        extracted_text=text_value,
    )
    session.add(resume)
    await session.commit()
    return resume.id


def vec(*pairs: tuple[int, float]) -> list[float]:
    v = [0.0] * DIM
    for index, value in pairs:
        v[index] = value
    return v


def row(index: int, section: str, embedding: list[float], **extra):
    text_value = extra.pop("chunk_text", f"{section} {index}")
    return {
        "chunk_index": index,
        "section": section,
        "chunk_text": text_value,
        "embedding": embedding,
        "embedding_model": "m1",
        "embedding_dimension": DIM,
        "content_hash": uuid.uuid4().hex + uuid.uuid4().hex,
        "source_hash": "s" * 64,
        "chunking_version": "chunking-v1:800:100",
        "chunk_metadata": {"section": section, "n": index},
        **extra,
    }


# ==========================================================================
# Migrations (each test gets its own throwaway database)
# ==========================================================================


async def _schema_facts(url: str) -> dict:
    eng = create_async_engine(url, poolclass=NullPool, connect_args={"timeout": 15})
    try:
        async with eng.connect() as conn:
            table = (
                await conn.execute(text("SELECT to_regclass('public.embedding_chunks')"))
            ).scalar()
            ext = (
                await conn.execute(
                    text("SELECT extversion FROM pg_extension WHERE extname='vector'")
                )
            ).scalar()
            col = (
                await conn.execute(
                    text(
                        "SELECT format_type(atttypid, atttypmod) FROM pg_attribute "
                        "WHERE attrelid = to_regclass('public.embedding_chunks') "
                        "AND attname='embedding'"
                    )
                )
            ).scalar()
            hnsw = (
                await conn.execute(
                    text(
                        "SELECT indexdef FROM pg_indexes WHERE tablename='embedding_chunks' "
                        "AND indexname='ix_embedding_chunks_embedding_hnsw'"
                    )
                )
            ).scalar()
            extractions = (
                await conn.execute(text("SELECT to_regclass('public.resume_extractions')"))
            ).scalar()
            version = (
                await conn.execute(text("SELECT version_num FROM alembic_version"))
            ).scalar()
        return {
            "table": table, "extension": ext, "column": col, "hnsw": hnsw,
            "extractions": extractions, "version": version,
        }  # fmt: skip
    finally:
        await eng.dispose()


def test_migration_creates_vector_table_extension_and_hnsw_index():
    with TempDatabase() as db:
        assert _alembic(db.url, "upgrade", "head").returncode == 0
        facts = _run(_schema_facts(db.url))
    assert facts["table"] == "embedding_chunks"
    assert facts["extension"]
    assert facts["column"] == "vector(1536)"
    assert "USING hnsw" in facts["hnsw"] and "vector_cosine_ops" in facts["hnsw"]
    assert facts["version"] == "202610010001"


def test_migration_downgrade_drops_only_the_new_table_and_upgrade_is_repeatable():
    with TempDatabase() as db:
        assert _alembic(db.url, "upgrade", "head").returncode == 0
        down = _alembic(db.url, "downgrade", "-1")
        assert down.returncode == 0, down.stderr
        after_down = _run(_schema_facts(db.url))
        assert after_down["table"] is None
        assert after_down["extractions"] == "resume_extractions"  # earlier work untouched
        assert after_down["version"] == "202609200001"
        up = _alembic(db.url, "upgrade", "head")
        assert up.returncode == 0, up.stderr
        assert _run(_schema_facts(db.url))["table"] == "embedding_chunks"


def test_full_downgrade_to_base_and_back():
    with TempDatabase() as db:
        assert _alembic(db.url, "upgrade", "head").returncode == 0
        assert _alembic(db.url, "downgrade", "base").returncode == 0
        assert _alembic(db.url, "upgrade", "head").returncode == 0
        assert _run(_schema_facts(db.url))["column"] == "vector(1536)"


def test_migration_preserves_existing_rows():
    async def seed(url):
        eng = create_async_engine(url, poolclass=NullPool, connect_args={"timeout": 15})
        async with eng.begin() as conn:
            await conn.execute(
                text(
                    "INSERT INTO resumes (id, original_filename, stored_filename, storage_path, "
                    "file_size, content_type, status, resume_vector) VALUES "
                    "(gen_random_uuid(), 'a.pdf', 'a-1.pdf', 'p', 1, 'application/pdf', "
                    "'UPLOADED', '\\x0102')"
                )
            )
        await eng.dispose()

    async def count(url):
        eng = create_async_engine(url, poolclass=NullPool, connect_args={"timeout": 15})
        async with eng.connect() as conn:
            r = (await conn.execute(text("SELECT resume_vector FROM resumes"))).scalar()
        await eng.dispose()
        return bytes(r)

    with TempDatabase() as db:
        assert _alembic(db.url, "upgrade", "202609200001").returncode == 0
        _run(seed(db.url))
        assert _alembic(db.url, "upgrade", "head").returncode == 0
        assert _run(count(db.url)) == b"\x01\x02"
        assert _alembic(db.url, "downgrade", "-1").returncode == 0
        assert _run(count(db.url)) == b"\x01\x02"


# ==========================================================================
# Storage
# ==========================================================================


async def test_vectors_round_trip_through_a_real_vector_column(session):
    resume_id = await make_resume(session)
    repo = EmbeddingChunkRepository(session)
    original = [((i * 37) % 101) / 101 - 0.5 for i in range(DIM)]

    await repo.replace_chunks(resume_id, [row(0, "skills", original)])

    (stored,) = await repo.list_for_resume(resume_id)
    assert len(stored.embedding) == DIM
    assert stored.embedding == pytest.approx(original, abs=1e-6)  # pgvector keeps float32
    assert stored.chunk_metadata == {"section": "skills", "n": 0}  # JSONB round trip


async def test_column_is_really_pgvector_not_text(session):
    kind = (
        await session.execute(
            text(
                "SELECT format_type(atttypid, atttypmod) FROM pg_attribute WHERE "
                "attrelid='embedding_chunks'::regclass AND attname='embedding'"
            )
        )
    ).scalar()
    assert kind == "vector(1536)"


async def test_database_rejects_a_wrong_dimension_vector(session):
    resume_id = await make_resume(session)
    with pytest.raises(DBAPIError):
        await session.execute(
            text(
                "INSERT INTO embedding_chunks (id, resume_id, chunk_index, section, chunk_text, "
                "embedding, embedding_model, embedding_dimension, content_hash, source_hash, "
                "chunking_version, metadata) VALUES (gen_random_uuid(), :r, 0, 's', 't', "
                "'[1,2,3]'::vector, 'm', 3, 'h', 's', 'v', '{}'::jsonb)"
            ),
            {"r": resume_id},
        )
    await session.rollback()


async def test_application_rejects_wrong_dimension_before_the_database(session):
    resume_id = await make_resume(session)
    with pytest.raises(Exception, match="dimensions"):
        await EmbeddingChunkRepository(session).replace_chunks(resume_id, [row(0, "s", [1.0] * 3)])
    assert await EmbeddingChunkRepository(session).list_for_resume(resume_id) == []


async def test_duplicate_chunk_text_for_one_resume_is_rejected_by_the_database(session):
    resume_id = await make_resume(session)
    a = row(0, "skills", vec((0, 1.0)), content_hash="d" * 64)
    b = row(1, "skills", vec((1, 1.0)), content_hash="d" * 64)
    with pytest.raises(EmbeddingConflictError):
        await EmbeddingChunkRepository(session).replace_chunks(resume_id, [a, b])


async def test_failed_replacement_rolls_back_and_keeps_previous_chunks(session):
    resume_id = await make_resume(session)
    repo = EmbeddingChunkRepository(session)
    await repo.replace_chunks(resume_id, [row(0, "skills", vec((0, 1.0)))])
    before = [c.id for c in await repo.list_for_resume(resume_id)]

    bad = [
        row(0, "x", vec((1, 1.0)), content_hash="d" * 64),
        row(1, "y", vec((2, 1.0)), content_hash="d" * 64),
    ]
    with pytest.raises(EmbeddingConflictError):
        await repo.replace_chunks(resume_id, bad)

    assert [c.id for c in await repo.list_for_resume(resume_id)] == before


async def test_deleting_a_resume_cascades_to_its_chunks(session):
    resume_id = await make_resume(session)
    repo = EmbeddingChunkRepository(session)
    await repo.replace_chunks(resume_id, [row(0, "skills", vec((0, 1.0)))])

    await session.execute(text("DELETE FROM resumes WHERE id = :r"), {"r": resume_id})
    await session.commit()

    assert await repo.count() == 0


async def test_chunks_of_a_missing_resume_are_rejected(session):
    with pytest.raises((EmbeddingConflictError, IntegrityError)):
        await EmbeddingChunkRepository(session).replace_chunks(
            uuid.uuid4(), [row(0, "s", vec((0, 1.0)))]
        )


# ==========================================================================
# Similarity search
# ==========================================================================


async def seeded(session):
    """Two resumes, four chunks, vectors at known angles from axis 0."""
    r1, r2 = await make_resume(session), await make_resume(session)
    repo = EmbeddingChunkRepository(session)
    await repo.replace_chunks(
        r1,
        [
            row(0, "skills", vec((0, 1.0))),  # cos = 1.0 with the query
            row(1, "experience", vec((0, 1.0), (1, 1.0))),  # cos = 0.7071
        ],
    )
    await repo.replace_chunks(
        r2,
        [
            row(0, "skills", vec((0, 1.0), (1, 3.0))),  # cos = 0.3162
            row(1, "education", vec((1, 1.0))),  # cos = 0
        ],
    )
    return repo, r1, r2


async def test_cosine_search_orders_by_similarity_with_exact_scores(session):
    repo, r1, r2 = await seeded(session)

    hits = await repo.search(vec((0, 1.0)), model="m1", dimension=DIM, top_k=10)

    assert [(h.chunk.resume_id, h.chunk.chunk_index) for h in hits] == [
        (r1, 0), (r1, 1), (r2, 0), (r2, 1),
    ]  # fmt: skip
    assert [round(h.score, 4) for h in hits] == [1.0, 0.7071, 0.3162, 0.0]


async def test_pgvector_scores_match_an_independent_python_computation(session):
    repo, r1, _ = await seeded(session)
    query = [((i * 13) % 17) / 17 for i in range(DIM)]
    hits = await repo.search(query, model="m1", dimension=DIM, top_k=10)
    for hit in hits:
        a, b = query, hit.chunk.embedding
        expected = sum(x * y for x, y in zip(a, b)) / (
            math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
        )
        assert hit.score == pytest.approx(expected, abs=1e-5)


async def test_search_top_k_limits_results(session):
    repo, *_ = await seeded(session)
    assert len(await repo.search(vec((0, 1.0)), model="m1", dimension=DIM, top_k=2)) == 2


async def test_search_filters_by_resume(session):
    repo, r1, r2 = await seeded(session)
    hits = await repo.search(vec((0, 1.0)), model="m1", dimension=DIM, top_k=10, resume_ids=[r2])
    assert {h.chunk.resume_id for h in hits} == {r2}


async def test_search_filters_by_section(session):
    repo, *_ = await seeded(session)
    hits = await repo.search(
        vec((0, 1.0)), model="m1", dimension=DIM, top_k=10, sections=["skills", "education"]
    )
    assert {h.chunk.section for h in hits} == {"skills", "education"}
    assert len(hits) == 3


async def test_search_combines_filters_and_min_score(session):
    repo, r1, r2 = await seeded(session)
    hits = await repo.search(
        vec((0, 1.0)), model="m1", dimension=DIM, top_k=10,
        resume_ids=[r1, r2], sections=["skills"], min_score=0.5,
    )  # fmt: skip
    assert [(h.chunk.resume_id, h.chunk.section) for h in hits] == [(r1, "skills")]


async def test_search_never_mixes_embedding_models(session):
    repo, r1, _ = await seeded(session)
    other = await make_resume(session)
    await repo.replace_chunks(other, [row(0, "skills", vec((0, 1.0)), embedding_model="m2")])

    hits = await repo.search(vec((0, 1.0)), model="m2", dimension=DIM, top_k=10)

    assert {h.chunk.resume_id for h in hits} == {other}


async def test_search_over_an_empty_table_is_empty(session):
    assert (
        await EmbeddingChunkRepository(session).search(
            vec((0, 1.0)), model="m1", dimension=DIM, top_k=5
        )
        == []
    )


async def test_search_can_use_the_hnsw_index(session):
    repo, *_ = await seeded(session)
    await session.execute(text("SET enable_seqscan = off"))
    plan = (
        await session.execute(
            text(
                "EXPLAIN SELECT id FROM embedding_chunks ORDER BY embedding <=> "
                f"'[{','.join(['0'] * (DIM - 1))},1]'::vector LIMIT 5"
            )
        )
    ).all()
    await session.execute(text("RESET enable_seqscan"))
    assert any("ix_embedding_chunks_embedding_hnsw" in line[0] for line in plan), plan


async def test_cache_lookup_returns_vectors_for_known_hashes(session):
    repo, r1, r2 = await seeded(session)
    stored = await repo.list_for_resume(r1)
    found = await repo.find_cached_vectors(
        [stored[0].content_hash, "missing"], model="m1", dimension=DIM
    )
    assert list(found) == [stored[0].content_hash]
    assert found[stored[0].content_hash] == pytest.approx(vec((0, 1.0)))
    assert (
        await repo.find_cached_vectors([stored[0].content_hash], model="other", dimension=DIM)
        == {}
    )


# ==========================================================================
# End to end through the API on PostgreSQL
# ==========================================================================


@pytest_asyncio.fixture
async def api(engine, tmp_path) -> AsyncGenerator[AsyncClient, None]:
    sessions = async_sessionmaker(engine, expire_on_commit=False)

    async def _db() -> AsyncGenerator[AsyncSession, None]:
        async with sessions() as s:
            yield s

    provider = FakeLLMProvider([], dimensions=DIM)
    service = LLMService(provider, enabled=True, max_input_chars=24000)
    app.dependency_overrides[get_db] = _db
    app.dependency_overrides[get_settings] = lambda: Settings(
        DATABASE_URL=ADMIN_URL, UPLOAD_DIRECTORY=str(tmp_path), LLM_ENABLED=True,
        OPENAI_API_KEY=None,
    )  # fmt: skip
    app.dependency_overrides[get_llm_service] = lambda: service
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        client.provider = provider  # type: ignore[attr-defined]
        yield client
    app.dependency_overrides.clear()
    reset_query_embedding_cache()


async def test_generate_search_and_status_end_to_end(api, session):
    upload = await api.post(
        "/api/v1/resumes/upload",
        files={"file": ("r.pdf", build_pdf(FULL_RESUME_TEXT), "application/pdf")},
    )
    resume_id = upload.json()["id"]

    first = await api.post(f"/api/v1/embeddings/resumes/{resume_id}/generate")
    again = await api.post(f"/api/v1/embeddings/resumes/{resume_id}/generate")
    status = await api.get(f"/api/v1/embeddings/resumes/{resume_id}/status")

    assert first.status_code == 200 and first.json()["chunk_count"] == 6
    assert again.json()["reused"] is True and len(api.provider.embed_calls) == 1
    assert status.json()["status"] == "ready"

    # Searching with a chunk's exact text finds that chunk first, score ~1.
    skills_text = "Skills\nPython, FastAPI, PostgreSQL, Docker, AWS, React"
    api.provider._embeddings[skills_text] = api.provider._hash_vector(skills_text)
    hit = await api.post(
        "/api/v1/embeddings/search",
        json={"query": skills_text, "top_k": 3, "resume_ids": [resume_id], "sections": ["skills"]},
    )
    results = hit.json()["results"]
    assert hit.status_code == 200 and len(results) == 1
    assert results[0]["section"] == "skills" and results[0]["score"] == pytest.approx(
        1.0, abs=1e-4
    )

    # TF-IDF column untouched by embedding generation.
    stored = (await session.execute(select(Resume))).scalar_one()
    assert stored.resume_vector is None


async def test_failed_regeneration_keeps_postgres_rows(api, session):
    upload = await api.post(
        "/api/v1/resumes/upload",
        files={"file": ("r.pdf", build_pdf(FULL_RESUME_TEXT), "application/pdf")},
    )
    resume_id = upload.json()["id"]
    await api.post(f"/api/v1/embeddings/resumes/{resume_id}/generate")
    before = (await session.execute(select(EmbeddingChunk.id))).scalars().all()

    from app.services.llm.llm_exceptions import LLMTimeoutError

    api.provider._embed_errors.append(LLMTimeoutError("slow"))
    failed = await api.post(
        f"/api/v1/embeddings/resumes/{resume_id}/generate", json={"force": True}
    )

    assert failed.status_code == 504
    await session.rollback()
    after = (await session.execute(select(EmbeddingChunk.id))).scalars().all()
    assert sorted(after) == sorted(before)
