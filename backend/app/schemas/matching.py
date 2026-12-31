"""Pydantic v2 schemas for the resume-to-job-description matching API."""

import uuid

from pydantic import BaseModel, ConfigDict, Field


class MatchRequest(BaseModel):
    """A job description to rank every stored resume against."""

    job_description: str = Field(
        min_length=20,
        max_length=20000,
        description="Free-text job description. Every uploaded resume is scored against this.",
    )
    top_n: int | None = Field(
        default=None,
        ge=1,
        description="Return only the top N matches. Omit to return every scored resume.",
    )


class CandidateMatchSchema(BaseModel):
    """One resume's similarity score against the submitted job description."""

    resume_id: uuid.UUID
    filename: str
    match_score: float = Field(
        ge=0.0,
        le=1.0,
        description=(
            "Cosine similarity in [0, 1] between the job description and this resume's "
            "extracted text — not a calibrated probability, just a ranking signal."
        ),
    )


class MatchResponse(BaseModel):
    """Every scorable resume, ranked by descending match_score."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "results": [
                    {
                        "resume_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
                        "filename": "jane_doe_resume.pdf",
                        "match_score": 0.4123,
                    },
                    {
                        "resume_id": "8b3f1a2e-1234-4a5b-9c6d-7e8f9a0b1c2d",
                        "filename": "john_smith_resume.pdf",
                        "match_score": 0.2871,
                    },
                ],
                "total_candidates_scored": 2,
            }
        }
    )

    results: list[CandidateMatchSchema] = Field(
        description="Sorted by match_score, descending. Empty if no resume could be scored."
    )
    total_candidates_scored: int = Field(
        description=(
            "How many uploaded resumes were actually scored — resumes whose PDF text "
            "could not be extracted are skipped, not scored as zero, and excluded from "
            "this count."
        )
    )
