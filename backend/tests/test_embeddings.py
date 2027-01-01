"""Embedding generation, caching, search and API behaviour.

Runs on the SQLite test database with a scripted fake provider - no network
and no paid calls. pgvector-specific behaviour (the `vector` column, `<=>`
queries, the HNSW index, migrations) is covered by
`test_embeddings_postgres.py` against a real PostgreSQL server.
"""

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import func, select, update

from app.api.deps import get_llm_service
from app.main import app
from app.models.embedding_chunk import EmbeddingChunk
from app.models.resume import Resume
from app.services.llm.embedding_provider import LLMEmbeddingProvider
from app.services.llm.llm_exceptions import (
    EmbeddingDimensionError,
    EmbeddingError,
    LLMProviderError,
    LLMTimeoutError,
)
from app.services.llm.llm_service import LLMService
from tests.conftest import TestSessionLocal
from tests.fixtures.fake_llm import FakeLLMProvider
from tests.fixtures.pdf_builder import CORRUPTED_PDF_BYTES, FULL_RESUME_TEXT, build_pdf

DIM = 1536
UPLOAD_URL = "/api/v1/resumes/upload"


def use_embedder(**kwargs) -> FakeLLMProvider:
    kwargs.setdefault("dimensions", DIM)
    enabled = kwargs.pop("enabled", True)
    provider = FakeLLMProvider([], **kwargs)
    service = LLMService(provider, enabled=enabled, max_input_chars=24000)
    app.dependency_overrides[get_llm_service] = lambda: service
    return provider


async def upload(client: AsyncClient, text: str = FULL_RESUME_TEXT) -> str:
    response = await client.post(
        UPLOAD_URL, files={"file": ("r.pdf", build_pdf(text), "application/pdf")}
    )
    assert response.status_code == 201
    return response.json()["id"]


async def generate(client: AsyncClient, resume_id: str, **body):
    return await client.post(f"/api/v1/embeddings/resumes/{resume_id}/generate", json=body or None)


async def rows(resume_id: str | None = None) -> list[EmbeddingChunk]:
    async with TestSessionLocal() as session:
        query = select(EmbeddingChunk).order_by(EmbeddingChunk.chunk_index)
        if resume_id:
            query = query.where(EmbeddingChunk.resume_id == uuid.UUID(resume_id))
        return list((await session.execute(query)).scalars().all())


# ==========================================================================
# Provider: validation, batching, failure
# ==========================================================================


def provider_for(fake: FakeLLMProvider, *, dims=DIM, batch=64) -> LLMEmbeddingProvider:
    return LLMEmbeddingProvider(
        LLMService(fake, enabled=True, max_input_chars=24000), dimensions=dims, batch_size=batch
    )


async def test_provider_returns_one_validated_vector_per_text():
    fake = FakeLLMProvider([], dimensions=DIM)
    vectors = await provider_for(fake).embed(["a", "b", "c"])
    assert len(vectors) == 3 and all(len(v) == DIM for v in vectors)


async def test_provider_batches_requests():
    fake = FakeLLMProvider([], dimensions=DIM)
    await provider_for(fake, batch=2).embed(["a", "b", "c", "d", "e"])
    assert [len(call) for call in fake.embed_calls] == [2, 2, 1]


async def test_provider_embeds_nothing_for_no_input():
    fake = FakeLLMProvider([], dimensions=DIM)
    assert await provider_for(fake).embed([]) == []
    assert fake.embed_calls == []


async def test_wrong_dimension_is_rejected():
    fake = FakeLLMProvider([], dimensions=DIM - 1)
    with pytest.raises(EmbeddingDimensionError):
        await provider_for(fake).embed(["a"])


async def test_non_finite_values_are_rejected():
    fake = FakeLLMProvider([], embeddings={"a": [float("nan")] * DIM}, dimensions=DIM)
    with pytest.raises(EmbeddingError):
        await provider_for(fake).embed(["a"])


async def test_wrong_vector_count_is_rejected():
    class Short(FakeLLMProvider):
        async def embed(self, texts):
            return (await super().embed(texts))[:-1]

    with pytest.raises(EmbeddingError):
        await provider_for(Short([], dimensions=DIM)).embed(["a", "b"])


@pytest.mark.parametrize("error", [LLMTimeoutError("t"), LLMProviderError("p", retryable=True)])
async def test_provider_errors_propagate(error):
    fake = FakeLLMProvider([], dimensions=DIM, embed_errors=[error])
    with pytest.raises(type(error)):
        await provider_for(fake).embed(["a"])


# ==========================================================================
# Generation
# ==========================================================================


async def test_generate_stores_one_chunk_per_section(client):
    fake = use_embedder()
    resume_id = await upload(client)

    response = await generate(client, resume_id)

    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "generated" and body["reused"] is False
    assert body["chunk_count"] == 6
    assert body["sections"] == {
        "summary": 1, "skills": 1, "education": 1,
        "experience": 1, "projects": 1, "certifications": 1,
    }  # fmt: skip
    assert body["embedding_model"] == "fake-embedding-model"
    assert body["embedding_dimension"] == DIM
    stored = await rows(resume_id)
    assert [r.chunk_index for r in stored] == list(range(6))
    assert all(len(r.embedding) == DIM and r.embedding_dimension == DIM for r in stored)
    assert len(fake.embed_calls) == 1 and len(fake.embed_calls[0]) == 6


async def test_contact_details_never_reach_the_provider(client):
    fake = use_embedder()
    resume_id = await upload(client)
    await generate(client, resume_id)

    sent = "\n".join(text for call in fake.embed_calls for text in call)
    for private in ("john.smith@example.com", "555-123-4567", "John Smith", "johnsmith"):
        assert private not in sent
    assert "Python" in sent


async def test_second_generation_is_reused_without_calling_the_provider(client):
    fake = use_embedder()
    resume_id = await upload(client)
    await generate(client, resume_id)
    before = await rows(resume_id)

    second = await generate(client, resume_id)

    assert second.json()["reused"] is True and second.json()["status"] == "reused"
    assert len(fake.embed_calls) == 1
    assert [r.id for r in await rows(resume_id)] == [r.id for r in before]


async def test_force_regenerates_and_replaces_rows(client):
    fake = use_embedder()
    resume_id = await upload(client)
    await generate(client, resume_id)
    before = {r.id for r in await rows(resume_id)}

    response = await generate(client, resume_id, force=True)

    assert response.json()["reused"] is False
    assert response.json()["chunks_embedded"] == 6 and response.json()["chunks_from_cache"] == 0
    assert len(fake.embed_calls) == 2
    after = await rows(resume_id)
    assert len(after) == 6 and not (before & {r.id for r in after})


async def test_changing_the_embedding_model_regenerates(client):
    use_embedder(embedding_model="model-a")
    resume_id = await upload(client)
    await generate(client, resume_id)

    fake_b = use_embedder(embedding_model="model-b")
    response = await generate(client, resume_id)

    assert response.json()["reused"] is False and response.json()["embedding_model"] == "model-b"
    assert len(fake_b.embed_calls) == 1
    assert {r.embedding_model for r in await rows(resume_id)} == {"model-b"}


async def test_identical_text_in_another_resume_reuses_stored_vectors(client):
    fake = use_embedder()
    first = await upload(client)
    await generate(client, first)
    second = await upload(client)

    response = await generate(client, second)

    assert response.json()["chunks_from_cache"] == 6 and response.json()["chunks_embedded"] == 0
    assert len(fake.embed_calls) == 1  # nothing new to embed: no second provider call
    assert len(await rows(second)) == 6


async def test_failed_generation_leaves_existing_embeddings_untouched(client):
    use_embedder()
    resume_id = await upload(client)
    await generate(client, resume_id)
    before = [(r.id, r.embedding, r.embedding_model) for r in await rows(resume_id)]

    use_embedder(embed_errors=[LLMTimeoutError("slow")], embedding_model="model-b")
    response = await generate(client, resume_id)

    assert response.status_code == 504
    assert [(r.id, r.embedding, r.embedding_model) for r in await rows(resume_id)] == before


async def test_failed_first_generation_stores_nothing(client):
    use_embedder(embed_errors=[LLMProviderError("boom", retryable=False)])
    resume_id = await upload(client)

    response = await generate(client, resume_id)

    assert response.status_code == 502
    assert await rows(resume_id) == []


async def test_wrong_dimension_from_provider_stores_nothing(client):
    use_embedder(dimensions=DIM - 4)
    resume_id = await upload(client)

    response = await generate(client, resume_id)

    assert response.status_code == 502
    assert await rows(resume_id) == []


async def test_failure_does_not_touch_other_resume_data(client):
    use_embedder(embed_errors=[LLMTimeoutError("slow")])
    resume_id = await upload(client)
    async with TestSessionLocal() as session:
        await session.execute(update(Resume).values(resume_vector=b"\x01\x02"))
        await session.commit()

    await generate(client, resume_id)

    async with TestSessionLocal() as session:
        stored = (await session.execute(select(Resume))).scalar_one()
    assert stored.resume_vector == b"\x01\x02"  # TF-IDF column is never used or altered


async def test_tfidf_vector_column_is_not_used_for_embeddings(client):
    use_embedder()
    resume_id = await upload(client)
    await generate(client, resume_id)
    async with TestSessionLocal() as session:
        stored = (await session.execute(select(Resume))).scalar_one()
    assert stored.resume_vector is None


async def test_unknown_resume_is_404(client):
    use_embedder()
    response = await generate(client, str(uuid.uuid4()))
    assert response.status_code == 404


async def test_invalid_resume_id_is_422(client):
    use_embedder()
    response = await client.post("/api/v1/embeddings/resumes/not-a-uuid/generate")
    assert response.status_code == 422


async def test_corrupted_pdf_is_a_clean_422(client):
    use_embedder()
    resume_id = await upload(client)
    async with TestSessionLocal() as session:
        stored = (await session.execute(select(Resume))).scalar_one()
        path = stored.storage_path
    with open(path, "wb") as handle:
        handle.write(CORRUPTED_PDF_BYTES)

    response = await generate(client, resume_id)

    assert response.status_code == 422
    assert await rows(resume_id) == []


async def test_resume_with_only_contact_details_has_nothing_to_embed(client):
    use_embedder()
    resume_id = await upload(client, "Jane Doe\njane@example.com\n+1 555 987 6543\n")

    response = await generate(client, resume_id)

    assert response.status_code == 422
    assert "embedded" in response.json()["message"]


async def test_disabled_llm_returns_503_and_stores_nothing(client):
    use_embedder(enabled=False)
    resume_id = await upload(client)

    response = await generate(client, resume_id)

    assert response.status_code == 503
    assert await rows(resume_id) == []


async def test_default_configuration_makes_no_provider_call(client):
    resume_id = await upload(client)
    response = await generate(client, resume_id)  # real service, LLM_ENABLED=false
    assert response.status_code == 503


async def test_duplicate_chunks_are_stored_once(client):
    fake = use_embedder()
    resume_id = await upload(client, "SKILLS\nPython\nPROJECTS\nA tool\nSKILLS\nPython\n")

    response = await generate(client, resume_id)

    assert response.json()["duplicate_chunks_dropped"] == 1
    assert len(await rows(resume_id)) == 2
    assert len(fake.embed_calls[0]) == 2


async def test_deleting_a_resume_removes_its_embeddings(client):
    use_embedder()
    resume_id = await upload(client)
    await generate(client, resume_id)

    assert (await client.delete(f"/api/v1/resumes/{resume_id}")).status_code == 204

    assert await rows(resume_id) == []


async def test_generation_does_not_modify_extraction_records(client):
    resume_id = await upload(client)
    await client.post("/api/v1/llm/parse-resume", json={"resume_id": resume_id})  # regex row
    use_embedder()
    async with TestSessionLocal() as session:
        from app.models.resume_extraction import ResumeExtraction

        before = (
            await session.execute(select(func.count()).select_from(ResumeExtraction))
        ).scalar()

    await generate(client, resume_id)

    async with TestSessionLocal() as session:
        after = (
            await session.execute(select(func.count()).select_from(ResumeExtraction))
        ).scalar()
    assert before == after == 1


# ==========================================================================
# Status
# ==========================================================================


async def test_status_not_generated_then_ready(client):
    use_embedder()
    resume_id = await upload(client)
    url = f"/api/v1/embeddings/resumes/{resume_id}/status"

    assert (await client.get(url)).json()["status"] == "not_generated"
    await generate(client, resume_id)
    body = (await client.get(url)).json()

    assert body["status"] == "ready" and body["chunk_count"] == 6
    assert body["embedding_model"] == "fake-embedding-model" and body["stale_reasons"] == []
    assert body["last_generated_at"]


async def test_status_reports_stale_after_model_change(client):
    use_embedder(embedding_model="model-a")
    resume_id = await upload(client)
    await generate(client, resume_id)
    use_embedder(embedding_model="model-b")

    body = (await client.get(f"/api/v1/embeddings/resumes/{resume_id}/status")).json()

    assert body["status"] == "stale" and body["stale_reasons"] == ["embedding_model_changed"]


async def test_status_works_when_llm_is_disabled(client):
    resume_id = await upload(client)
    response = await client.get(f"/api/v1/embeddings/resumes/{resume_id}/status")
    assert response.status_code == 200 and response.json()["status"] == "not_generated"


async def test_status_of_unknown_resume_is_404(client):
    response = await client.get(f"/api/v1/embeddings/resumes/{uuid.uuid4()}/status")
    assert response.status_code == 404


# ==========================================================================
# Job descriptions
# ==========================================================================


async def test_job_embedding_is_cached(client):
    fake = use_embedder()
    url = "/api/v1/embeddings/jobs/generate"

    first = await client.post(url, json={"description": "Senior Python engineer"})
    second = await client.post(url, json={"description": "Senior Python engineer"})

    assert first.json()["cached"] is False and second.json()["cached"] is True
    assert first.json()["content_hash"] == second.json()["content_hash"]
    assert first.json()["embedding"] is None  # vector only on request
    assert len(fake.embed_calls) == 1


async def test_job_embedding_can_return_the_vector(client):
    use_embedder()
    response = await client.post(
        "/api/v1/embeddings/jobs/generate",
        json={"description": "Backend developer", "include_vector": True},
    )
    assert len(response.json()["embedding"]) == DIM


async def test_job_cache_is_keyed_by_model(client):
    use_embedder(embedding_model="model-a")
    url = "/api/v1/embeddings/jobs/generate"
    await client.post(url, json={"description": "Backend developer"})
    fake_b = use_embedder(embedding_model="model-b")

    again = await client.post(url, json={"description": "Backend developer"})

    assert again.json()["cached"] is False and len(fake_b.embed_calls) == 1


@pytest.mark.parametrize(
    "body",
    [{}, {"description": ""}, {"description": "   "}, {"description": "x" * 20001},
     {"description": "ok", "extra": 1}],
)  # fmt: skip
async def test_job_request_validation(client, body):
    use_embedder()
    response = await client.post("/api/v1/embeddings/jobs/generate", json=body)
    assert response.status_code == 422


async def test_job_contact_details_are_not_sent(client):
    fake = use_embedder()
    await client.post(
        "/api/v1/embeddings/jobs/generate",
        json={"description": "Python role. Apply to hr@corp.com or +1 555 123 4567"},
    )
    assert "hr@corp.com" not in fake.embed_calls[0][0]


async def test_job_embedding_failure_is_safe(client):
    use_embedder(embed_errors=[LLMTimeoutError("t")])
    response = await client.post(
        "/api/v1/embeddings/jobs/generate", json={"description": "Python role"}
    )
    assert response.status_code == 504 and response.json()["success"] is False


# ==========================================================================
# Search
# ==========================================================================


def axis(index: int) -> list[float]:
    vector = [0.0] * DIM
    vector[index] = 1.0
    return vector


class TopicEmbedder(FakeLLMProvider):
    """Maps text to an axis by keyword, so similarity is predictable."""

    TOPICS = {"python": 0, "java": 1, "sales": 2}

    async def embed(self, texts):
        self.embed_calls.append(list(texts))
        vectors = []
        for text in texts:
            lowered = text.lower()
            vector = [0.0] * DIM
            for word, position in self.TOPICS.items():
                if word in lowered:
                    vector[position] += 1.0
            vector[DIM - 1] = 0.05  # keep every vector non-zero
            vectors.append(vector)
        return vectors


def use_topics() -> TopicEmbedder:
    provider = TopicEmbedder([], dimensions=DIM)
    service = LLMService(provider, enabled=True, max_input_chars=24000)
    app.dependency_overrides[get_llm_service] = lambda: service
    return provider


async def two_resumes(client):
    py = await upload(client, "SKILLS\nPython, FastAPI\nEXPERIENCE\nBuilt Python services\n")
    jv = await upload(client, "SKILLS\nJava, Spring\nEXPERIENCE\nBuilt Java services\n")
    await generate(client, py)
    await generate(client, jv)
    return py, jv


async def search(client, **body):
    body.setdefault("query", "python developer")
    return await client.post("/api/v1/embeddings/search", json=body)


async def test_search_ranks_by_cosine_similarity(client):
    use_topics()
    py, jv = await two_resumes(client)

    response = await search(client, top_k=4)

    results = response.json()["results"]
    assert response.status_code == 200 and len(results) == 4
    assert results[0]["resume_id"] == py and results[-1]["resume_id"] == jv
    scores = [r["score"] for r in results]
    assert scores == sorted(scores, reverse=True)
    assert results[0]["score"] > 0.9 and results[-1]["score"] < 0.1
    assert {"chunk_id", "chunk_index", "section", "text", "metadata"} <= results[0].keys()


async def test_search_respects_top_k(client):
    use_topics()
    await two_resumes(client)
    assert len((await search(client, top_k=1)).json()["results"]) == 1


async def test_search_filters_by_resume(client):
    use_topics()
    py, jv = await two_resumes(client)
    results = (await search(client, resume_ids=[jv])).json()["results"]
    assert results and {r["resume_id"] for r in results} == {jv}


async def test_search_filters_by_section(client):
    use_topics()
    await two_resumes(client)
    results = (await search(client, sections=["skills"], top_k=10)).json()["results"]
    assert results and {r["section"] for r in results} == {"skills"}


async def test_search_combines_filters_and_min_score(client):
    use_topics()
    py, jv = await two_resumes(client)
    results = (
        await search(client, resume_ids=[py, jv], sections=["experience"], min_score=0.5)
    ).json()["results"]
    assert [r["resume_id"] for r in results] == [py]


async def test_search_ignores_vectors_from_other_models(client):
    use_topics()
    await two_resumes(client)
    provider = TopicEmbedder([], dimensions=DIM, embedding_model="model-b")
    service = LLMService(provider, enabled=True, max_input_chars=24000)
    app.dependency_overrides[get_llm_service] = lambda: service

    assert (await search(client)).json()["results"] == []


async def test_search_with_no_embeddings_returns_empty(client):
    use_topics()
    response = await search(client)
    assert response.status_code == 200 and response.json()["results"] == []


async def test_search_query_embedding_is_cached(client):
    provider = use_topics()
    await search(client)
    second = await search(client)
    assert second.json()["query_cached"] is True
    assert sum(1 for call in provider.embed_calls if call == ["python developer"]) == 1


@pytest.mark.parametrize(
    "body",
    [{"query": ""}, {"query": "  "}, {"query": "x", "top_k": 0}, {"query": "x", "top_k": 51},
     {"query": "x", "sections": ["nonsense"]}, {"query": "x", "min_score": 2},
     {"query": "x", "resume_ids": ["nope"]}, {"query": "x", "bogus": 1}, {}],
)  # fmt: skip
async def test_search_validation(client, body):
    use_topics()
    assert (await client.post("/api/v1/embeddings/search", json=body)).status_code == 422


async def test_search_failure_is_safe(client):
    use_embedder(embed_errors=[LLMProviderError("secret upstream detail")])
    response = await search(client)
    assert response.status_code == 502 and response.json()["success"] is False


async def test_search_when_disabled_is_503(client):
    use_embedder(enabled=False)
    assert (await search(client)).status_code == 503
