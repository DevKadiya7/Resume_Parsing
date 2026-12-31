"""Shared cache-through helper for a resume's extracted PDF text.

Both `ResumeClassificationService` and `ResumeMatchingService` need a
resume's plain text and previously re-extracted it from the PDF on every
single call — for `/match`, that meant re-reading and re-running PyMuPDF
over *every* stored resume on *every* request. Measured on 1,000 resumes:
~15.5s per request, almost entirely I/O, none of it necessary, since a
resume's extracted text never changes once the underlying PDF is written
(there is no "edit an uploaded resume" feature — a changed resume is always
a new upload with a new ID).

Two entry points, for two different concurrency situations:

  * `get_or_extract_text` — extract-then-persist in one call. Only safe when
    nothing else is concurrently using the same `ResumeRepository`'s
    session, which is true for `ResumeClassificationService` (one resume
    per request).
  * `extract_text_only` — extraction with **no database access at all**.
    `ResumeMatchingService` needs this: it extracts many resumes at once via
    `asyncio.gather`, and a single `AsyncSession` cannot be used
    concurrently — SQLAlchemy raises `IllegalStateChangeError` /
    `InvalidRequestError` if two coroutines both try to `execute()`/
    `commit()` on it at the same time, even for unrelated rows. Persisting
    the result back to the database has to happen afterward, sequentially.
"""

import asyncio
from pathlib import Path

from app.core.logger import get_logger
from app.exceptions.custom_exceptions import StorageException
from app.models.resume import Resume
from app.repositories.resume_repository import ResumeRepository
from app.services.extractors import text_extractor

logger = get_logger(__name__)


async def extract_text_only(resume: Resume) -> str:
    """Return `resume`'s extracted PDF text, touching the database only to read.

    Reading `resume.extracted_text` here is just Python attribute access on
    an already-loaded object (from an earlier `ResumeRepository` fetch) —
    not a new query — so this never opens or uses a session, and is safe to
    call concurrently across many different `Resume` objects at once (e.g.
    via `asyncio.gather`). It does not cache a freshly-extracted result
    anywhere; the caller is responsible for persisting it if it wants that.
    """
    if resume.extracted_text is not None:
        return resume.extracted_text

    try:
        pdf_bytes = await asyncio.to_thread(Path(resume.storage_path).read_bytes)
    except OSError as exc:
        logger.exception("Stored resume file missing on disk: resume_id=%s", resume.id)
        raise StorageException("The stored resume file could not be read from disk.") from exc

    return await asyncio.to_thread(text_extractor.extract_text, pdf_bytes)


async def get_or_extract_text(resume: Resume, resume_repository: ResumeRepository) -> str:
    """Return `resume`'s extracted PDF text, computing and caching it if needed.

    Combines `extract_text_only` with persisting the result — only safe to
    call when the caller isn't also concurrently using
    `resume_repository`'s session elsewhere (true for
    `ResumeClassificationService`, which handles one resume per request).
    `ResumeMatchingService` cannot use this directly for that reason; see
    the module docstring.

    Raises whatever `text_extractor.extract_text` raises on a genuine first
    extraction (`CorruptedPdfException`, `EncryptedPdfException`,
    `EmptyPdfException`) or `StorageException` if the file is missing from
    disk. A resume that failed extraction once is *not* remembered as
    permanently broken and is retried on the next call: those failures are
    rare enough, and re-attempting a fast-failing PDF open is cheap enough,
    that the added complexity of caching "known broken" isn't worth it —
    unlike the extraction of a large, valid resume, which is the case
    actually worth avoiding twice.
    """
    already_cached = resume.extracted_text is not None
    text = await extract_text_only(resume)

    if not already_cached:
        await resume_repository.save_extracted_text(resume.id, text)
        resume.extracted_text = text  # keep the in-memory object consistent

    return text
