"""Anti-hallucination guard: keep only what the resume text actually supports.

An LLM told "never invent anything" can still do so. This module checks the
checkable claims in an extraction against the source text and discards what
it cannot find. It is a filter, not a verifier of truth: it catches invented
emails, phone numbers, links, employers, institutions and skills; it cannot
catch a wrong-but-present value (a real skill attached to the wrong job).

Everything dropped is counted (per field) so callers can store and surface
how much of a model's output was unsupported — a rising count is a signal
the prompt or model needs attention.
"""

import re
import unicodedata
from collections import Counter
from dataclasses import dataclass, field

from app.schemas.llm_extraction import LLMResumeExtraction

_COMPANY_SUFFIXES = {
    "inc", "llc", "ltd", "corp", "corporation", "co", "company", "limited", "pvt", "plc", "gmbh",
}  # fmt: skip
_TOKEN = re.compile(r"[a-z0-9][a-z0-9+#.\-]*", re.IGNORECASE)
_SUMMARY_MIN_OVERLAP = 0.8
_MIN_PHONE_DIGITS = 7


def _normalize(text: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text)).lower().strip()


@dataclass
class GroundingReport:
    """What was discarded, by field."""

    dropped: Counter[str] = field(default_factory=Counter)

    @property
    def total(self) -> int:
        return sum(self.dropped.values())


class _Source:
    """Checks claims against one resume's text."""

    def __init__(self, text: str) -> None:
        self.text = _normalize(text)
        self.digits = re.sub(r"\D", "", text)

    def has_phrase(self, phrase: str | None) -> bool:
        """Exact phrase present, or every meaningful token present as a whole word."""
        if not phrase:
            return False
        needle = _normalize(phrase)
        if needle in self.text:
            return True
        tokens = [t for t in _TOKEN.findall(needle) if t.rstrip(".") not in _COMPANY_SUFFIXES]
        return bool(tokens) and all(self.has_word(t) for t in tokens)

    def has_word(self, word: str) -> bool:
        pattern = rf"(?<!\w){re.escape(_normalize(word))}(?!\w)"
        return re.search(pattern, self.text) is not None

    def has_phone(self, phone: str | None) -> bool:
        digits = re.sub(r"\D", "", phone or "")
        return len(digits) >= _MIN_PHONE_DIGITS and digits in self.digits

    def has_url(self, url: str | None) -> bool:
        if not url:
            return False
        core = re.sub(r"^(https?://)?(www\.)?", "", _normalize(url)).rstrip("/")
        return bool(core) and core in self.text

    def has_name(self, name: str | None) -> bool:
        tokens = [t for t in re.split(r"[\s,]+", name or "") if len(t.strip(".")) >= 2]
        return bool(tokens) and all(self.has_word(t.strip(".")) for t in tokens)

    def has_year(self, year: int | None) -> bool:
        return year is not None and str(year) in self.text

    def supports_summary(self, summary: str) -> bool:
        words = [w for w in _TOKEN.findall(_normalize(summary)) if len(w) >= 4]
        if not words:
            return True
        found = sum(1 for w in words if self.has_word(w))
        return found / len(words) >= _SUMMARY_MIN_OVERLAP


def ground_extraction(
    extraction: LLMResumeExtraction, source_text: str
) -> tuple[LLMResumeExtraction, GroundingReport]:
    """Return a copy of `extraction` without unsupported claims, plus a report."""
    source = _Source(source_text)
    report = GroundingReport()
    data = extraction.model_copy(deep=True)

    def keep(value: str | None, ok: bool, label: str) -> str | None:
        if value is None:
            return None
        if ok:
            return value
        report.dropped[label] += 1
        return None

    data.candidate_name = keep(data.candidate_name, source.has_name(data.candidate_name), "name")
    email = data.email
    data.email = keep(email, bool(email) and _normalize(email or "") in source.text, "email")
    data.phone = keep(data.phone, source.has_phone(data.phone), "phone")
    data.linkedin = keep(data.linkedin, source.has_url(data.linkedin), "linkedin")
    data.github = keep(data.github, source.has_url(data.github), "github")
    data.portfolio = keep(data.portfolio, source.has_url(data.portfolio), "portfolio")
    if data.summary is not None:
        data.summary = keep(data.summary, source.supports_summary(data.summary), "summary")

    for attribute in ("skills", "technical_skills", "soft_skills", "languages"):
        kept = []
        for item in getattr(data, attribute):
            if source.has_word(item):
                kept.append(item)
            else:
                report.dropped[attribute] += 1
        setattr(data, attribute, kept)

    education = []
    for entry in data.education:
        entry.institution = keep(
            entry.institution, source.has_phrase(entry.institution), "institution"
        )
        if entry.graduation_year is not None and not source.has_year(entry.graduation_year):
            report.dropped["graduation_year"] += 1
            entry.graduation_year = None
        for date_field in ("start_date", "end_date"):
            value = getattr(entry, date_field)
            if value is not None and not source.has_year(value.year):
                report.dropped[date_field] += 1
                setattr(entry, date_field, None)
        if any((entry.institution, entry.degree, entry.field_of_study)):
            education.append(entry)
        else:
            report.dropped["education_entry"] += 1
    data.education = education

    experience = []
    for job in data.experience:
        job.company = keep(job.company, source.has_phrase(job.company), "company")
        job.job_title = keep(job.job_title, source.has_phrase(job.job_title), "job_title")
        for date_field in ("start_date", "end_date"):
            value = getattr(job, date_field)
            if value is not None and not source.has_year(value.year):
                report.dropped[date_field] += 1
                setattr(job, date_field, None)
        if job.company or job.job_title:
            experience.append(job)
        else:
            report.dropped["experience_entry"] += 1
    data.experience = experience

    projects = []
    for project in data.projects:
        project.name = keep(project.name, source.has_phrase(project.name), "project_name")
        if project.name:
            projects.append(project)
        else:
            report.dropped["project_entry"] += 1
    data.projects = projects

    certifications = []
    for cert in data.certifications:
        cert.name = keep(cert.name, source.has_phrase(cert.name), "certification_name")
        if cert.name:
            certifications.append(cert)
        else:
            report.dropped["certification_entry"] += 1
    data.certifications = certifications

    return data, report
