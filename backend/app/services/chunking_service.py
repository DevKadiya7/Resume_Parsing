"""Semantic chunking of resume text for embedding.

    cleaned text -> sections (by heading) -> redact contact details -> pack
    whole lines/sentences into size-bounded chunks (with overlap) -> dedupe

Design choices
--------------
* Sections, not blind windows: a "skills" chunk and an "experience" chunk
  embed very differently, and retrieval can filter by section.
* Sentences are never cut mid-way unless a single sentence alone exceeds the
  chunk size (then it is split at whitespace as a last resort).
* Overlap repeats the trailing whole units of the previous chunk of the same
  section, so context that straddles a boundary is findable from both sides.
* Privacy: the block before the first heading (name, email, phone, address)
  is classified `personal_info` and is NOT embedded, and emails / phone
  numbers / URLs inside embedded sections are replaced with placeholders. The
  provider never receives contact details; nothing about this is needed for
  semantic search over skills and experience.
* Deterministic: same text + same config -> same chunks, same hashes. That is
  what makes embedding reuse by content hash safe.
"""

import hashlib
import re
from dataclasses import dataclass, field
from enum import Enum

# Bump when the algorithm or its output shape changes, so stored chunks made
# by an older version are regenerated.
CHUNKING_ALGORITHM_VERSION = "chunking-v1"


class Section(str, Enum):
    PERSONAL_INFO = "personal_info"
    SUMMARY = "summary"
    SKILLS = "skills"
    EDUCATION = "education"
    EXPERIENCE = "experience"
    PROJECTS = "projects"
    CERTIFICATIONS = "certifications"
    OTHER = "other"


# Sections whose text is never sent to an embedding provider.
NON_EMBEDDED_SECTIONS = frozenset({Section.PERSONAL_INFO})

_HEADING_ALIASES: dict[Section, tuple[str, ...]] = {
    Section.SUMMARY: (
        "summary",
        "professional summary",
        "career summary",
        "profile",
        "professional profile",
        "objective",
        "career objective",
        "about me",
        "about",
    ),
    Section.SKILLS: (
        "skills",
        "technical skills",
        "key skills",
        "core skills",
        "core competencies",
        "skills and technologies",
        "technologies",
        "tech stack",
    ),
    Section.EDUCATION: (
        "education",
        "academic background",
        "academics",
        "qualifications",
        "education and training",
    ),
    Section.EXPERIENCE: (
        "experience",
        "work experience",
        "professional experience",
        "employment",
        "employment history",
        "work history",
        "career history",
        "internships",
        "internship experience",
    ),
    Section.PROJECTS: ("projects", "personal projects", "academic projects", "key projects"),
    Section.CERTIFICATIONS: (
        "certifications",
        "certificates",
        "licenses",
        "licenses and certifications",
        "courses",
        "training",
    ),
    Section.OTHER: (
        "awards",
        "achievements",
        "honors",
        "languages",
        "interests",
        "hobbies",
        "publications",
        "volunteering",
        "references",
        "extracurricular activities",
    ),
}
_HEADING_LOOKUP: dict[str, Section] = {
    alias: section for section, aliases in _HEADING_ALIASES.items() for alias in aliases
}

_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_URL = re.compile(r"(?:https?://|www\.)\S+|\b(?:linkedin|github|gitlab)\.com/\S+", re.IGNORECASE)
_PHONE = re.compile(r"(?<!\w)\+?\d[\d\s().-]{7,}\d(?!\w)")
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+(?=\S)")
_WHITESPACE = re.compile(r"[ \t]+")


@dataclass(frozen=True)
class ChunkingConfig:
    chunk_size: int = 800
    overlap: int = 100

    def __post_init__(self) -> None:
        if self.chunk_size < 50:
            raise ValueError("chunk_size must be at least 50 characters")
        if self.overlap < 0 or self.overlap >= self.chunk_size // 2:
            raise ValueError("overlap must be >= 0 and less than half of chunk_size")

    @property
    def version(self) -> str:
        """Identifies algorithm + config: stored chunks are stale if this changes."""
        return f"{CHUNKING_ALGORITHM_VERSION}:{self.chunk_size}:{self.overlap}"


@dataclass(frozen=True)
class TextChunk:
    index: int
    section: Section
    text: str  # exactly what is embedded (includes the section label line)
    content_hash: str
    metadata: dict[str, object] = field(default_factory=dict)


@dataclass(frozen=True)
class ChunkingResult:
    chunks: list[TextChunk]
    source_hash: str  # sha256 of the input text
    duplicates_dropped: int = 0
    skipped_sections: tuple[str, ...] = ()


def sha256_hex(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def redact_contact_details(text: str) -> tuple[str, dict[str, int]]:
    """Replace emails, URLs and phone numbers with placeholders; return counts."""
    counts = {"email": 0, "url": 0, "phone": 0}

    def _sub(pattern: re.Pattern[str], placeholder: str, key: str, value: str) -> str:
        result, n = pattern.subn(placeholder, value)
        counts[key] += n
        return result

    text = _sub(_EMAIL, "[email]", "email", text)
    text = _sub(_URL, "[link]", "url", text)
    text = _sub(_PHONE, "[phone]", "phone", text)
    return text, {k: v for k, v in counts.items() if v}


def _normalise(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")
    lines = [_WHITESPACE.sub(" ", line).strip() for line in text.split("\n")]
    return "\n".join(lines).strip()


def _heading_section(line: str) -> Section | None:
    candidate = line.strip().rstrip(":").strip().lower()
    candidate = re.sub(r"\s*&\s*", " and ", candidate)
    if not candidate or len(candidate) > 40:
        return None
    return _HEADING_LOOKUP.get(candidate)


def _looks_like_name(line: str) -> bool:
    words = line.split()
    return 1 <= len(words) <= 4 and all(
        w[:1].isupper() and w.replace("-", "").replace("'", "").replace(".", "").isalpha()
        for w in words
    )


def _strip_personal_header(text: str) -> str:
    """For text with no headings, drop the name/contact lines at the very top.

    Without headings there is no `personal_info` block to exclude, so the
    leading name-like line and any contact lines among the first few lines
    are removed before the rest is treated as one section.
    """
    lines = text.split("\n")
    kept: list[str] = []
    for position, line in enumerate(lines):
        if position == 0 and _looks_like_name(line):
            continue
        if position < 6 and (_EMAIL.search(line) or _URL.search(line) or _PHONE.search(line)):
            continue
        kept.append(line)
    return "\n".join(kept).strip()


def split_sections(text: str) -> list[tuple[Section, str]]:
    """Split normalised text into `(section, body)` pairs in document order.

    Text before the first recognised heading is `personal_info`. A document
    with no recognisable headings at all becomes one `other` section, so an
    unusual layout is still searchable rather than dropped.
    """
    sections: list[tuple[Section, list[str]]] = [(Section.PERSONAL_INFO, [])]
    found_heading = False
    for line in text.split("\n"):
        heading = _heading_section(line) if line else None
        if heading is not None:
            found_heading = True
            sections.append((heading, []))
        else:
            sections[-1][1].append(line)
    if not found_heading:
        body = _strip_personal_header(text)
        return [(Section.OTHER, body)] if body else []
    merged: list[tuple[Section, str]] = []
    for section, lines in sections:
        body = "\n".join(lines).strip()
        if body:
            merged.append((section, body))
    return merged


def _units(body: str, limit: int) -> list[str]:
    """Break a section body into whole lines/sentences, none longer than `limit`."""
    units: list[str] = []
    for line in body.split("\n"):
        line = line.strip()
        if not line:
            continue
        for sentence in _SENTENCE_END.split(line):
            sentence = sentence.strip()
            while len(sentence) > limit:
                cut = sentence.rfind(" ", 0, limit)
                cut = cut if cut > 0 else limit
                units.append(sentence[:cut].strip())
                sentence = sentence[cut:].strip()
            if sentence:
                units.append(sentence)
    return units


def _pack(units: list[str], size: int, overlap: int) -> list[str]:
    """Greedy-pack units into chunks of at most `size`, repeating <= `overlap` chars."""
    chunks: list[list[str]] = []
    current: list[str] = []
    length = 0
    for unit in units:
        added = len(unit) + (1 if current else 0)
        if current and length + added > size:
            chunks.append(current)
            carried: list[str] = []
            carried_len = 0
            for previous in reversed(current):
                if carried_len + len(previous) + 1 > overlap:
                    break
                carried.insert(0, previous)
                carried_len += len(previous) + 1
            current = carried
            length = sum(len(u) for u in current) + max(len(current) - 1, 0)
            added = len(unit) + (1 if current else 0)
            if length + added > size:  # carried text would crowd the unit out
                current, length, added = [], 0, len(unit)
        current.append(unit)
        length += added
    if current and (not chunks or current != chunks[-1]):
        chunks.append(current)
    return ["\n".join(chunk) for chunk in chunks]


class ChunkingService:
    """Turns resume text into embeddable, de-duplicated, section-tagged chunks."""

    def __init__(self, config: ChunkingConfig | None = None) -> None:
        self.config = config or ChunkingConfig()

    def chunk(self, text: str | None) -> ChunkingResult:
        """Chunk `text`. Empty or heading-less/garbled input yields few or no chunks."""
        cleaned = _normalise(text or "")
        source_hash = sha256_hex(cleaned)
        if not cleaned:
            return ChunkingResult(chunks=[], source_hash=source_hash)

        chunks: list[TextChunk] = []
        seen: set[str] = set()
        duplicates = 0
        skipped: list[str] = []
        for section, body in split_sections(cleaned):
            if section in NON_EMBEDDED_SECTIONS:
                skipped.append(section.value)
                continue
            redacted, redactions = redact_contact_details(body)
            label = section.value.replace("_", " ").title()
            # Reserve room for "<Label>\n" so the stored text stays within size.
            budget = self.config.chunk_size - len(label) - 1
            pieces = _pack(_units(redacted, budget), budget, self.config.overlap)
            for position, piece in enumerate(pieces):
                full = f"{label}\n{piece}"
                digest = sha256_hex(full)
                if digest in seen:
                    duplicates += 1
                    continue
                seen.add(digest)
                chunks.append(
                    TextChunk(
                        index=len(chunks),
                        section=section,
                        text=full,
                        content_hash=digest,
                        metadata={
                            "section": section.value,
                            "section_chunk": position,
                            "section_chunks": len(pieces),
                            "chars": len(full),
                            "redactions": redactions,
                        },
                    )
                )
        return ChunkingResult(
            chunks=chunks,
            source_hash=source_hash,
            duplicates_dropped=duplicates,
            skipped_sections=tuple(skipped),
        )
