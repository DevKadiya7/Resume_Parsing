"""Tests for the resume-to-job-description matching endpoint.

Uses the same real PDF fixtures as `test_resume_management.py` (Alice —
Python/FastAPI/Docker; Bob — Java/Spring Boot, product management; Carol —
bare-minimum Python only) so ranking correctness can be asserted on real,
distinguishable content rather than synthetic placeholder text.
"""

from pathlib import Path

import pytest
from httpx import ASGITransport, AsyncClient

from app.api import deps
from app.core.config import Settings, get_settings
from app.db.database import Base, get_db
from app.main import app
from app.services.extractors import text_extractor
from tests.conftest import TEN_MB, _override_get_db, test_engine
from tests.fixtures.management_pdfs import ALICE_TEXT, BOB_TEXT, CAROL_TEXT
from tests.fixtures.pdf_builder import build_empty_pdf, build_pdf

UPLOAD_URL = "/api/v1/resumes/upload"
MATCH_URL = "/api/v1/resumes/match"

PYTHON_BACKEND_JOB = (
    "We are hiring a Backend Developer with strong Python experience. "
    "The ideal candidate has hands-on experience with FastAPI, Docker, "
    "and building scalable REST APIs. Experience with containerized "
    "deployments is a plus."
)


async def _upload(client: AsyncClient, text: str, filename: str) -> str:
    files = {"file": (filename, build_pdf(text), "application/pdf")}
    response = await client.post(UPLOAD_URL, files=files)
    assert response.status_code == 201
    return response.json()["id"]


async def test_match_ranks_more_relevant_resume_higher(client: AsyncClient) -> None:
    """A Python/FastAPI/Docker resume must outrank a Java/product-management one."""
    alice_id = await _upload(client, ALICE_TEXT, "alice.pdf")
    bob_id = await _upload(client, BOB_TEXT, "bob.pdf")

    response = await client.post(MATCH_URL, json={"job_description": PYTHON_BACKEND_JOB})

    assert response.status_code == 200
    body = response.json()
    assert body["total_candidates_scored"] == 2

    ranked_ids = [r["resume_id"] for r in body["results"]]
    assert ranked_ids.index(alice_id) < ranked_ids.index(bob_id)


async def test_match_scores_are_real_and_sorted(client: AsyncClient) -> None:
    await _upload(client, ALICE_TEXT, "alice.pdf")
    await _upload(client, BOB_TEXT, "bob.pdf")
    await _upload(client, CAROL_TEXT, "carol.pdf")

    response = await client.post(MATCH_URL, json={"job_description": PYTHON_BACKEND_JOB})

    assert response.status_code == 200
    results = response.json()["results"]
    assert len(results) == 3

    scores = [r["match_score"] for r in results]
    assert scores == sorted(scores, reverse=True), "results must be sorted descending"
    assert all(0.0 <= s <= 1.0 for s in scores)
    # Real, distinct cosine similarities — not a placeholder constant.
    assert len(set(scores)) > 1


async def test_match_respects_top_n(client: AsyncClient) -> None:
    await _upload(client, ALICE_TEXT, "alice.pdf")
    await _upload(client, BOB_TEXT, "bob.pdf")
    await _upload(client, CAROL_TEXT, "carol.pdf")

    response = await client.post(
        MATCH_URL, json={"job_description": PYTHON_BACKEND_JOB, "top_n": 2}
    )

    assert response.status_code == 200
    body = response.json()
    assert len(body["results"]) == 2
    # top_n limits the returned rows, not how many resumes were scored.
    assert body["total_candidates_scored"] == 3


async def test_match_with_no_resumes_returns_empty(client: AsyncClient) -> None:
    response = await client.post(MATCH_URL, json={"job_description": PYTHON_BACKEND_JOB})

    assert response.status_code == 200
    body = response.json()
    assert body["results"] == []
    assert body["total_candidates_scored"] == 0


async def test_match_rejects_too_short_job_description(client: AsyncClient) -> None:
    response = await client.post(MATCH_URL, json={"job_description": "short"})

    assert response.status_code == 422


async def test_match_rejects_missing_job_description(client: AsyncClient) -> None:
    response = await client.post(MATCH_URL, json={})

    assert response.status_code == 422


async def test_match_skips_unscorable_resume_without_failing_others(
    client: AsyncClient,
) -> None:
    """An empty/unreadable PDF must be skipped, not crash the whole request."""
    good_id = await _upload(client, ALICE_TEXT, "alice.pdf")
    files = {"file": ("empty.pdf", build_empty_pdf(), "application/pdf")}
    upload_response = await client.post(UPLOAD_URL, files=files)
    # An empty PDF is rejected at upload time (no extractable text is caught
    # during /parse, not /upload) — either way, confirm matching only ever
    # reports resumes it could actually score.
    if upload_response.status_code == 201:
        pass  # uploaded fine; extraction happens lazily inside /match

    response = await client.post(MATCH_URL, json={"job_description": PYTHON_BACKEND_JOB})

    assert response.status_code == 200
    body = response.json()
    result_ids = [r["resume_id"] for r in body["results"]]
    assert good_id in result_ids
    assert body["total_candidates_scored"] >= 1


async def test_match_response_never_includes_zero_score_for_unscorable_resume(
    client: AsyncClient,
) -> None:
    """A skipped resume must be absent from results, never silently scored 0."""
    files = {"file": ("empty.pdf", build_empty_pdf(), "application/pdf")}
    upload_response = await client.post(UPLOAD_URL, files=files)
    if upload_response.status_code != 201:
        return  # rejected at upload time; nothing to assert about matching

    empty_id = upload_response.json()["id"]
    response = await client.post(MATCH_URL, json={"job_description": PYTHON_BACKEND_JOB})

    assert response.status_code == 200
    result_ids = {r["resume_id"] for r in response.json()["results"]}
    assert empty_id not in result_ids


# --------------------------------------------------------------------------
# Caching — extracted text and vectors persisted across requests
# --------------------------------------------------------------------------


async def test_match_extracts_text_only_once_across_requests(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A second /match call must reuse the DB-cached text, not re-read the PDF.

    Each request in this test gets a genuinely fresh AsyncSession (see
    conftest's per-request `get_db` override), so the resume object loaded
    on the second call is a brand-new Python object that knows nothing
    about the first call's in-memory state — the only way it can already
    have `extracted_text` set is if the first call actually persisted it to
    the database. This is an end-to-end proof of persistence, not just of
    in-process caching.
    """
    await _upload(client, ALICE_TEXT, "alice.pdf")

    extract_calls = {"n": 0}
    original_extract_text = text_extractor.extract_text

    def counting_extract_text(pdf_bytes: bytes) -> str:
        extract_calls["n"] += 1
        return original_extract_text(pdf_bytes)

    monkeypatch.setattr(text_extractor, "extract_text", counting_extract_text)

    first = await client.post(MATCH_URL, json={"job_description": PYTHON_BACKEND_JOB})
    assert first.status_code == 200
    assert extract_calls["n"] == 1

    second = await client.post(MATCH_URL, json={"job_description": PYTHON_BACKEND_JOB})
    assert second.status_code == 200
    assert extract_calls["n"] == 1, "second /match call re-extracted a cached resume's text"


async def test_match_handles_many_resumes_concurrently(client: AsyncClient) -> None:
    """Regression guard for the concurrent-session bug.

    An earlier version of the concurrent vector-computation phase also
    tried to persist to the database from within `asyncio.gather`, which
    SQLAlchemy correctly rejects (a single `AsyncSession` cannot be used by
    two coroutines at once) — every resume beyond the first silently ended
    up skipped. This uploads enough resumes that the bug, if reintroduced,
    reliably shows up as `total_candidates_scored` being less than the
    number uploaded.
    """
    texts = [ALICE_TEXT, BOB_TEXT, CAROL_TEXT] * 3  # 9 resumes, first-time cache misses
    for index, text in enumerate(texts):
        await _upload(client, text, f"resume_{index}.pdf")

    response = await client.post(MATCH_URL, json={"job_description": PYTHON_BACKEND_JOB})

    assert response.status_code == 200
    body = response.json()
    assert body["total_candidates_scored"] == len(texts)
    assert len(body["results"]) == len(texts)


async def test_classify_extracts_text_only_once_across_requests(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """/classify must also benefit from the shared text cache, not just /match."""
    resume_id = await _upload(client, ALICE_TEXT, "alice.pdf")

    extract_calls = {"n": 0}
    original_extract_text = text_extractor.extract_text

    def counting_extract_text(pdf_bytes: bytes) -> str:
        extract_calls["n"] += 1
        return original_extract_text(pdf_bytes)

    monkeypatch.setattr(text_extractor, "extract_text", counting_extract_text)

    first = await client.post(f"/api/v1/resumes/{resume_id}/classify")
    assert first.status_code == 200
    assert extract_calls["n"] == 1

    second = await client.post(f"/api/v1/resumes/{resume_id}/classify")
    assert second.status_code == 200
    assert extract_calls["n"] == 1, "second /classify call re-extracted a cached resume's text"


async def test_match_and_classify_share_the_same_text_cache(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Text extracted by one feature must be reusable by the other."""
    resume_id = await _upload(client, ALICE_TEXT, "alice.pdf")

    extract_calls = {"n": 0}
    original_extract_text = text_extractor.extract_text

    def counting_extract_text(pdf_bytes: bytes) -> str:
        extract_calls["n"] += 1
        return original_extract_text(pdf_bytes)

    monkeypatch.setattr(text_extractor, "extract_text", counting_extract_text)

    classify_response = await client.post(f"/api/v1/resumes/{resume_id}/classify")
    assert classify_response.status_code == 200
    assert extract_calls["n"] == 1

    match_response = await client.post(MATCH_URL, json={"job_description": PYTHON_BACKEND_JOB})
    assert match_response.status_code == 200
    assert extract_calls["n"] == 1, "/match re-extracted text /classify had already cached"


# --------------------------------------------------------------------------
# Model unavailable — must fail clearly, not silently skip every resume
# --------------------------------------------------------------------------


@pytest.fixture
async def client_without_model(tmp_path: Path):
    """A client whose matching/classification vectorizer points at no artifacts.

    Mirrors `test_classification.py`'s fixture of the same name/intent.
    """
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    empty_artifacts = tmp_path / "no-artifacts"
    empty_artifacts.mkdir()

    def _override_get_settings() -> Settings:
        return Settings(
            APP_NAME="Resume Parsing Service",
            DEBUG=False,
            DATABASE_URL="sqlite+aiosqlite:///:memory:",
            UPLOAD_DIRECTORY=str(tmp_path),
            MAX_FILE_SIZE=TEN_MB,
            ML_ARTIFACTS_DIRECTORY=str(empty_artifacts),
        )

    deps.reset_ml_model_service()
    app.dependency_overrides[get_db] = _override_get_db
    app.dependency_overrides[get_settings] = _override_get_settings

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as async_client:
        yield async_client

    app.dependency_overrides.clear()
    deps.reset_ml_model_service()
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


async def test_match_returns_503_when_model_missing_not_empty_results(
    client_without_model: AsyncClient,
) -> None:
    """A model-wide failure must surface as 503, never as 'zero candidates scored.'

    Matching now depends on the classifier's vectorizer for every resume —
    if that vectorizer can't load, the correct response is one clear error,
    not a 200 with an empty/short result list that looks like every resume
    just happened to be unscorable.
    """
    await _upload(client_without_model, ALICE_TEXT, "alice.pdf")

    response = await client_without_model.post(
        MATCH_URL, json={"job_description": PYTHON_BACKEND_JOB}
    )

    assert response.status_code == 503
    assert response.json()["success"] is False
