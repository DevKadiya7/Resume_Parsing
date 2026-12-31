"""Pydantic v2 schemas for LLM-based resume extraction.

`LLMResumeExtraction` is the contract an LLM must satisfy. It is deliberately
shaped so that an incomplete answer is valid (every field is optional or
defaults to empty) — a model that cannot find something must say "null",
never guess — while an answer of the *wrong shape* is rejected outright.

Conversion helpers map to and from the pre-existing `ParsedResumeData`, so
the LLM path and the regex path produce one uniform structure and the
existing parsed-data tables/endpoints keep working unchanged.
"""

import datetime
import re
import uuid
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.models.resume_extraction import ExtractionMethod, ExtractionStatus, FallbackReason
from app.models.social_profile import SocialPlatform
from app.schemas.parsed_resume import (
    CertificationSchema,
    EducationSchema,
    ExperienceSchema,
    ParsedResumeData,
    PersonalInfoSchema,
    ProjectSchema,
    SocialProfileSchema,
)

# Bump when the shape of `LLMResumeExtraction` changes incompatibly. Stored
# on every extraction row; a mismatch makes stored results non-reusable.
EXTRACTION_SCHEMA_VERSION = 1

_MAX_LIST_ITEMS = 200
_MAX_ENTRIES = 50
_ISO_FULL = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})$")
_ISO_MONTH = re.compile(r"^(\d{4})-(\d{1,2})$")
_YEAR_ONLY = re.compile(r"^(\d{4})$")
_OPEN_ENDED = {"present", "current", "now", "ongoing", "today", "till date", "to date"}

# Limits mirror the columns the data can later be persisted into.
_SHORT = 255


def _clean_str(value: Any, limit: int = _SHORT) -> str | None:
    """Coerce a scalar to a stripped, length-capped string; blank/non-scalar -> None."""
    if value is None or isinstance(value, bool):
        return None
    if not isinstance(value, (str, int, float)):
        return None
    text = str(value).strip()
    return text[:limit] if text else None


def _clean_str_list(value: Any, limit: int = _SHORT) -> list[str]:
    """Normalise a list of strings: drop blanks/non-scalars, dedupe case-insensitively, cap."""
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError("expected a list of strings")
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in value:
        text = _clean_str(item, limit)
        if text is None or text.lower() in seen:
            continue
        seen.add(text.lower())
        cleaned.append(text)
        if len(cleaned) >= _MAX_LIST_ITEMS:
            break
    return cleaned


def parse_partial_date(value: Any) -> datetime.date | None:
    """Parse `YYYY-MM-DD`, `YYYY-MM` or `YYYY` (and `Present`-like words -> None).

    Partial dates map to the first day of the period, matching how the
    existing parser stores month/year-only dates. Anything unparseable is
    `None` — one bad date must not discard an otherwise good extraction.
    """
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    text = _clean_str(value, 40)
    if text is None or text.lower() in _OPEN_ENDED:
        return None
    for pattern, parts in ((_ISO_FULL, 3), (_ISO_MONTH, 2), (_YEAR_ONLY, 1)):
        match = pattern.match(text)
        if match:
            numbers = [int(g) for g in match.groups()]
            year = numbers[0]
            month = numbers[1] if parts >= 2 else 1
            day = numbers[2] if parts == 3 else 1
            try:
                return datetime.date(year, month, day)
            except ValueError:
                return None
    return None


class _Lenient(BaseModel):
    """Ignore unknown keys (a chatty model must not break validation)."""

    model_config = ConfigDict(extra="ignore")


class ExtractedEducation(_Lenient):
    institution: str | None = None
    degree: str | None = None
    field_of_study: str | None = None
    graduation_year: int | None = None
    start_date: datetime.date | None = None
    end_date: datetime.date | None = None
    grade: str | None = None

    @field_validator("institution", "degree", "field_of_study", mode="before")
    @classmethod
    def _short(cls, value: Any) -> str | None:
        return _clean_str(value)

    @field_validator("grade", mode="before")
    @classmethod
    def _grade(cls, value: Any) -> str | None:
        return _clean_str(value, 50)

    @field_validator("graduation_year", mode="before")
    @classmethod
    def _year(cls, value: Any) -> int | None:
        text = _clean_str(value, 10)
        if text is None or not text.isdigit():
            return None
        year = int(text)
        return year if 1950 <= year <= datetime.date.today().year + 10 else None

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def _date(cls, value: Any) -> datetime.date | None:
        return parse_partial_date(value)


class ExtractedExperience(_Lenient):
    company: str | None = None
    job_title: str | None = None
    location: str | None = None
    start_date: datetime.date | None = None
    end_date: datetime.date | None = None
    is_current: bool = False
    duration_text: str | None = None
    description: str | None = None

    @field_validator("company", "job_title", "location", "duration_text", mode="before")
    @classmethod
    def _short(cls, value: Any) -> str | None:
        return _clean_str(value)

    @field_validator("description", mode="before")
    @classmethod
    def _long(cls, value: Any) -> str | None:
        return _clean_str(value, 5000)

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def _date(cls, value: Any) -> datetime.date | None:
        return parse_partial_date(value)

    @field_validator("is_current", mode="before")
    @classmethod
    def _bool(cls, value: Any) -> Any:
        return False if value is None else value


class ExtractedProject(_Lenient):
    name: str | None = None
    description: str | None = None
    technologies: list[str] = Field(default_factory=list)

    @field_validator("name", mode="before")
    @classmethod
    def _short(cls, value: Any) -> str | None:
        return _clean_str(value)

    @field_validator("description", mode="before")
    @classmethod
    def _long(cls, value: Any) -> str | None:
        return _clean_str(value, 5000)

    @field_validator("technologies", mode="before")
    @classmethod
    def _techs(cls, value: Any) -> list[str]:
        return _clean_str_list(value, 100)


class ExtractedCertification(_Lenient):
    name: str | None = None
    issuer: str | None = None
    date: datetime.date | None = None

    @field_validator("name", "issuer", mode="before")
    @classmethod
    def _short(cls, value: Any) -> str | None:
        return _clean_str(value)

    @field_validator("date", mode="before")
    @classmethod
    def _date(cls, value: Any) -> datetime.date | None:
        return parse_partial_date(value)


class LLMResumeExtraction(_Lenient):
    """The structured information an LLM extracts from one resume's text."""

    candidate_name: str | None = None
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    summary: str | None = None
    skills: list[str] = Field(default_factory=list)
    technical_skills: list[str] = Field(default_factory=list)
    soft_skills: list[str] = Field(default_factory=list)
    education: list[ExtractedEducation] = Field(default_factory=list)
    experience: list[ExtractedExperience] = Field(default_factory=list)
    projects: list[ExtractedProject] = Field(default_factory=list)
    certifications: list[ExtractedCertification] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    linkedin: str | None = None
    github: str | None = None
    portfolio: str | None = None

    @field_validator("candidate_name", "email", mode="before")
    @classmethod
    def _short(cls, value: Any) -> str | None:
        return _clean_str(value)

    @field_validator("phone", mode="before")
    @classmethod
    def _phone(cls, value: Any) -> str | None:
        return _clean_str(value, 50)

    @field_validator("location", mode="before")
    @classmethod
    def _location(cls, value: Any) -> str | None:
        return _clean_str(value, 500)

    @field_validator("summary", mode="before")
    @classmethod
    def _summary(cls, value: Any) -> str | None:
        return _clean_str(value, 5000)

    @field_validator("linkedin", "github", "portfolio", mode="before")
    @classmethod
    def _url(cls, value: Any) -> str | None:
        return _clean_str(value, 1000)

    @field_validator("skills", "technical_skills", "soft_skills", "languages", mode="before")
    @classmethod
    def _strings(cls, value: Any) -> list[str]:
        return _clean_str_list(value)

    @field_validator("education", "experience", "projects", "certifications", mode="before")
    @classmethod
    def _entries(cls, value: Any) -> list[Any]:
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("expected a list of objects")
        return value[:_MAX_ENTRIES]


# --------------------------------------------------------------------------
# Conversion to / from the pre-existing ParsedResumeData
# --------------------------------------------------------------------------


def _dedupe_sorted(*groups: list[str]) -> list[str]:
    merged: dict[str, str] = {}
    for group in groups:
        for item in group:
            merged.setdefault(item.lower(), item)
    return sorted(merged.values(), key=str.lower)


def to_parsed_resume_data(extraction: LLMResumeExtraction) -> ParsedResumeData:
    """Project an extraction onto the legacy `ParsedResumeData` shape.

    Lossy by necessity — soft skills, languages and exact graduation years
    have no column in the legacy tables, so they live only in the stored
    extraction JSON. Soft skills are deliberately *not* merged into
    `skills`: that list feeds the global skill catalog and statistics,
    which are technical-skill based.
    """
    social: list[SocialProfileSchema] = []
    for platform, url in (
        (SocialPlatform.LINKEDIN, extraction.linkedin),
        (SocialPlatform.GITHUB, extraction.github),
        (SocialPlatform.PORTFOLIO, extraction.portfolio),
    ):
        if url:
            social.append(SocialProfileSchema(platform=platform, url=url))

    education = []
    for entry in extraction.education:
        end_date = entry.end_date
        if end_date is None and entry.graduation_year is not None:
            end_date = datetime.date(entry.graduation_year, 1, 1)
        education.append(
            EducationSchema(
                institution=entry.institution,
                degree=entry.degree,
                field_of_study=entry.field_of_study,
                start_date=entry.start_date,
                end_date=end_date,
                grade=entry.grade,
            )
        )

    return ParsedResumeData(
        personal_info=PersonalInfoSchema(
            full_name=extraction.candidate_name,
            email=extraction.email,
            phone=extraction.phone,
            address=extraction.location,
            summary=extraction.summary,
        ),
        skills=_dedupe_sorted(extraction.skills, extraction.technical_skills),
        education=education,
        experience=[
            ExperienceSchema(
                company=e.company,
                job_title=e.job_title,
                location=e.location,
                start_date=e.start_date,
                end_date=e.end_date,
                is_current=e.is_current,
                description=e.description,
            )
            for e in extraction.experience
        ],
        projects=[
            ProjectSchema(
                name=p.name,
                description=p.description,
                technologies=(", ".join(p.technologies)[:1000] or None),
            )
            for p in extraction.projects
        ],
        certifications=[
            CertificationSchema(name=c.name, issuer=c.issuer, date=c.date)
            for c in extraction.certifications
        ],
        social_profiles=social,
    )


def from_parsed_resume_data(parsed: ParsedResumeData) -> LLMResumeExtraction:
    """Express a regex-parser result in the LLM extraction shape (uniform API output)."""
    urls = {profile.platform: profile.url for profile in parsed.social_profiles}
    info = parsed.personal_info
    return LLMResumeExtraction(
        candidate_name=info.full_name,
        email=info.email,
        phone=info.phone,
        location=info.address,
        summary=info.summary,
        skills=parsed.skills,
        # The regex parser only recognises a curated *technical* skill catalog.
        technical_skills=parsed.skills,
        education=[
            ExtractedEducation(
                institution=e.institution,
                degree=e.degree,
                field_of_study=e.field_of_study,
                graduation_year=e.end_date.year if e.end_date else None,
                start_date=e.start_date,
                end_date=e.end_date,
                grade=e.grade,
            )
            for e in parsed.education
        ],
        experience=[
            ExtractedExperience(
                company=e.company,
                job_title=e.job_title,
                location=e.location,
                start_date=e.start_date,
                end_date=e.end_date,
                is_current=e.is_current,
                description=e.description,
            )
            for e in parsed.experience
        ],
        projects=[
            ExtractedProject(
                name=p.name,
                description=p.description,
                technologies=[t.strip() for t in (p.technologies or "").split(",") if t.strip()],
            )
            for p in parsed.projects
        ],
        certifications=[
            ExtractedCertification(name=c.name, issuer=c.issuer, date=c.date)
            for c in parsed.certifications
        ],
        linkedin=urls.get(SocialPlatform.LINKEDIN),
        github=urls.get(SocialPlatform.GITHUB),
        portfolio=urls.get(SocialPlatform.PORTFOLIO),
    )


# --------------------------------------------------------------------------
# API request / response
# --------------------------------------------------------------------------


class ParseResumeLLMRequest(BaseModel):
    """Body of `POST /llm/parse-resume`."""

    model_config = ConfigDict(extra="forbid")

    resume_id: uuid.UUID
    force: bool = Field(
        default=False,
        description="Re-run extraction even if an identical, reusable result already exists. "
        "Creates a new version.",
    )
    save_to_parsed_tables: bool = Field(
        default=False,
        description="Also write the result into the legacy parsed-data tables used by "
        "`GET /resumes/{id}/parsed` — only if the resume has not been parsed yet. "
        "Existing parsed data is never overwritten.",
    )


class ExtractionResponse(BaseModel):
    """A stored extraction, its provenance, and the legacy-shaped view of it."""

    success: bool = True
    resume_id: uuid.UUID
    extraction_id: uuid.UUID
    version: int
    extraction_method: ExtractionMethod
    status: ExtractionStatus
    fallback_reason: FallbackReason | None = None
    model_name: str | None = None
    pipeline_version: str
    schema_version: int
    extraction_timestamp: datetime.datetime
    reused: bool = Field(description="True when an existing identical result was returned.")
    truncated: bool = Field(description="True if the resume text was cut to the LLM input cap.")
    ungrounded_dropped: int = Field(
        description="Model-produced items discarded because they were not found in the resume."
    )
    data: LLMResumeExtraction
    parsed: ParsedResumeData = Field(description="Same data in the legacy ParsedResumeData shape.")
    saved_to_parsed_tables: bool = False
    parsed_tables_skipped_reason: str | None = None
