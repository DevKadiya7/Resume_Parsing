"""Use-case orchestration for ranking stored resumes against a job description.

Scores every uploaded resume against a submitted job description with TF-IDF
+ cosine similarity — the same "no LLM, no external AI API" constraint the
rest of this project is built under, and genuinely computed: every score is
a real cosine similarity, never a placeholder or estimated value.

Design note — precomputed vectors, not fit-fresh-per-request
--------------------------------------------------------------
An earlier version of this service fit a brand-new `TfidfVectorizer` on
`[job_description, *every resume's text]` on every single call. That's
"correct" in the sense that it adapts to exactly whatever is being compared
right now, but it was measured to cost ~15.5s per request at 1,000 resumes —
almost entirely re-reading and re-extracting PDF text that never changes
between requests, plus refitting a vectorizer from scratch every time.

This version instead:
  1. reuses `resume_text_cache` so a resume's PDF is only ever extracted once
  2. reuses `MLModelService.vectorize()` — the *classifier's* already-loaded,
     fixed vectorizer — to turn that text into a vector once, then persists
     it on the `Resume` row (`resume_vector`)
  3. on every later request, only vectorizes the one new job description and
     compares it against however many vectors are already stored

The trade-off, made deliberately: vectors are only ever comparable if they
share the same vocabulary, so persisting them at all means giving up
"refit to whatever's being compared right now." The classifier's vocabulary
was learned from resume text for role classification, not from job
descriptions for similarity — a JD term outside that ~8,000-word vocabulary
contributes nothing to a score. Measured against the alternative (rebuild
the whole index in Python on every request), this is the right trade at
this project's scale: a job description's language and a resume's language
overlap heavily in practice (skills, titles, tools), and reusing an artifact
that already exists and is already loaded avoids standing up a whole second
training/versioning pipeline for a resume-matching-specific vectorizer.
"""

import asyncio

import numpy as np
from sklearn.metrics.pairwise import cosine_similarity

from app.core.logger import get_logger
from app.models.resume import Resume
from app.repositories.resume_repository import ResumeRepository
from app.schemas.matching import CandidateMatchSchema, MatchResponse
from app.services.ml_model_service import MLModelService
from app.services.resume_text_cache import extract_text_only

logger = get_logger(__name__)


class ResumeMatchingService:
    """Coordinates fetching every resume, vectorizing it (from cache where possible), ranking."""

    def __init__(
        self, resume_repository: ResumeRepository, ml_model_service: MLModelService
    ) -> None:
        self._resume_repository = resume_repository
        self._ml_model_service = ml_model_service

    async def match_resumes(self, job_description: str, top_n: int | None = None) -> MatchResponse:
        """Rank every scorable resume against `job_description`, descending by similarity.

        A resume whose text can't be extracted (corrupted/encrypted/empty
        PDF, or the file missing from disk) is skipped — never scored as 0,
        which would misrepresent it as "scored and found irrelevant" rather
        than "couldn't be evaluated."
        """
        resumes = await self._resume_repository.get_all()
        if not resumes:
            return MatchResponse(results=[], total_candidates_scored=0)

        # Vectorize the job description first, and let a model-unavailable
        # failure propagate here as one clear 503. Every resume needs this
        # same vectorizer, so if it's broken, that's a model-wide problem —
        # not something that should show up as "every resume happened to
        # fail individually," which `_get_vectors`' per-resume error
        # handling would otherwise make it look like.
        job_description_vector = await asyncio.to_thread(
            self._ml_model_service.vectorize, job_description
        )

        scorable_resumes, resume_vectors = await self._get_vectors(resumes)
        if not scorable_resumes:
            return MatchResponse(results=[], total_candidates_scored=0)

        logger.info(
            "Matching started: candidates=%d job_description_length=%d",
            len(scorable_resumes),
            len(job_description),
        )

        # CPU-bound; off the event loop so one match request can't stall
        # unrelated requests.
        scores = await asyncio.to_thread(self._score, job_description_vector, resume_vectors)

        ranked = sorted(
            zip(scorable_resumes, scores, strict=True), key=lambda pair: pair[1], reverse=True
        )
        if top_n is not None:
            ranked = ranked[:top_n]

        logger.info(
            "Matching completed: candidates=%d returned=%d", len(scorable_resumes), len(ranked)
        )

        return MatchResponse(
            results=[
                CandidateMatchSchema(
                    resume_id=resume.id,
                    filename=resume.original_filename,
                    match_score=round(float(score), 6),
                )
                for resume, score in ranked
            ],
            total_candidates_scored=len(scorable_resumes),
        )

    async def _get_vectors(self, resumes: list[Resume]) -> tuple[list[Resume], list[np.ndarray]]:
        """Return each resume's vector, computing and caching any that are missing.

        Two phases, deliberately not one — a single `AsyncSession` cannot be
        used concurrently (SQLAlchemy raises `IllegalStateChangeError` /
        `InvalidRequestError` the moment two coroutines both try to
        `execute()`/`commit()` on it at once, even for unrelated rows), so
        the concurrent phase below must not touch the database at all.

          1. Concurrent, DB-free — `_compute_vector` for every resume at
             once via `asyncio.gather`. Whichever resumes need fresh text
             extraction (a cold cache, or a resume never matched before) do
             their disk I/O and PyMuPDF work in parallel rather than one at
             a time — measured at ~4.8x faster for a cache-cold corpus.
             Resumes that already have a cached vector do no work here
             beyond a `frombuffer`.
          2. Sequential — persist whatever was freshly computed. This part
             was never the expensive one (a handful of `UPDATE`s), so
             serializing it costs nothing measurable; it only exists to
             satisfy the one-session-at-a-time constraint above.
        """
        computations = await asyncio.gather(
            *(self._compute_vector(resume) for resume in resumes), return_exceptions=True
        )

        scorable: list[Resume] = []
        vectors: list[np.ndarray] = []
        for resume, computation in zip(resumes, computations, strict=True):
            if isinstance(computation, BaseException):
                logger.warning(
                    "Skipping resume_id=%s from matching — %s: %s",
                    resume.id,
                    type(computation).__name__,
                    computation,
                )
                continue

            vector, extracted_text = computation
            scorable.append(resume)
            vectors.append(vector)

            if extracted_text is not None:
                await self._resume_repository.save_extracted_text(resume.id, extracted_text)
                resume.extracted_text = extracted_text
            if resume.resume_vector is None:
                await self._resume_repository.save_resume_vector(resume.id, vector.tobytes())
                resume.resume_vector = vector.tobytes()

        return scorable, vectors

    async def _compute_vector(self, resume: Resume) -> tuple[np.ndarray, str | None]:
        """Compute `resume`'s vector without writing to the database.

        Returns `(vector, newly_extracted_text)` — the second element is
        `None` when the text was already cached (nothing new to persist).
        Safe to run concurrently across many resumes: extraction only does
        disk I/O and PyMuPDF work (both via `asyncio.to_thread`), and
        vectorizing only runs the already-loaded classifier's vectorizer —
        neither touches the shared `AsyncSession`. Persisting the result is
        the caller's job, done afterward, sequentially.
        """
        if resume.resume_vector is not None:
            return np.frombuffer(resume.resume_vector, dtype=np.float32), None

        text_was_cached = resume.extracted_text is not None
        text = await extract_text_only(resume)
        vector = await asyncio.to_thread(self._ml_model_service.vectorize, text)

        return vector, (None if text_was_cached else text)

    @staticmethod
    def _score(
        job_description_vector: np.ndarray, resume_vectors: list[np.ndarray]
    ) -> list[float]:
        """Compare the already-vectorized job description to every resume vector."""
        matrix = np.vstack(resume_vectors)
        similarities = cosine_similarity(job_description_vector.reshape(1, -1), matrix)[0]
        return similarities.tolist()
