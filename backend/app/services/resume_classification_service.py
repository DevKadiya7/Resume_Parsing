"""Use-case orchestration for classifying a stored resume.

Fetches the resume record, gets its extracted text (cached after the first
call — see `resume_text_cache`), and hands that to `MLModelService` — the
same shape as `ResumeParsingService`, keeping the API route a thin adapter
with no ML logic in it.
"""

import asyncio
import uuid

from app.core.logger import get_logger
from app.exceptions.custom_exceptions import ResumeNotFoundException
from app.models.resume import Resume
from app.repositories.resume_repository import ResumeRepository
from app.schemas.classification import ClassificationResponse, RolePredictionSchema
from app.services.ml_model_service import MLModelService
from app.services.resume_text_cache import get_or_extract_text

logger = get_logger(__name__)

DEFAULT_TOP_K = 3


class ResumeClassificationService:
    """Coordinates resume retrieval, text extraction, and model prediction."""

    def __init__(
        self,
        resume_repository: ResumeRepository,
        ml_model_service: MLModelService,
    ) -> None:
        self._resume_repository = resume_repository
        self._ml_model_service = ml_model_service

    async def classify_resume(
        self, resume_id: uuid.UUID, top_k: int = DEFAULT_TOP_K
    ) -> ClassificationResponse:
        """Classify the resume identified by `resume_id`.

        The model is scored against the PDF's full extracted text rather than
        the parsed entities, because that is what it was trained on — feeding
        it a condensed summary of skills would be a different input
        distribution. A resume therefore does not need to be parsed first.
        """
        resume = await self._get_resume_or_404(resume_id)

        logger.info("Classification started: resume_id=%s top_k=%d", resume_id, top_k)

        text = await get_or_extract_text(resume, self._resume_repository)
        # Scoring is blocking and CPU-bound; off the event loop so one
        # classification cannot stall unrelated requests.
        predictions = await asyncio.to_thread(self._ml_model_service.predict, text, top_k)

        best = predictions[0]
        logger.info(
            "Classification completed: resume_id=%s role=%s confidence=%.4f",
            resume_id,
            best.role,
            best.confidence,
        )

        return ClassificationResponse(
            resume_id=resume_id,
            predicted_role=best.role,
            confidence=best.confidence,
            top_predictions=[
                RolePredictionSchema(role=prediction.role, confidence=prediction.confidence)
                for prediction in predictions
            ],
            classifier_version=self._ml_model_service.model_version(),
        )

    async def _get_resume_or_404(self, resume_id: uuid.UUID) -> Resume:
        resume = await self._resume_repository.get_by_id(resume_id)
        if resume is None:
            raise ResumeNotFoundException("Resume not found.")
        return resume
