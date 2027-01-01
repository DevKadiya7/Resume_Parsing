"""Semantic chunking: sections, overlap, sentence safety, privacy, dedupe."""

import pytest

from app.services.chunking_service import (
    ChunkingConfig,
    ChunkingService,
    Section,
    redact_contact_details,
    sha256_hex,
    split_sections,
)
from tests.fixtures.pdf_builder import FULL_RESUME_TEXT


def chunk(text, size=800, overlap=100):
    return ChunkingService(ChunkingConfig(size, overlap)).chunk(text)


def test_resume_is_split_into_one_chunk_per_section():
    result = chunk(FULL_RESUME_TEXT)
    assert [c.section for c in result.chunks] == [
        Section.SUMMARY,
        Section.SKILLS,
        Section.EDUCATION,
        Section.EXPERIENCE,
        Section.PROJECTS,
        Section.CERTIFICATIONS,
    ]
    assert [c.index for c in result.chunks] == list(range(6))


def test_personal_information_block_is_never_embedded():
    result = chunk(FULL_RESUME_TEXT)
    assert result.skipped_sections == ("personal_info",)
    joined = "\n".join(c.text for c in result.chunks)
    for private in ("John Smith", "john.smith@example.com", "555-123-4567", "johnsmith"):
        assert private not in joined


def test_contact_details_inside_sections_are_redacted():
    text = "SUMMARY\nEmail me at a.b@corp.io or +1 (555) 123-4567, see https://x.dev/me\n"
    result = chunk(text)
    body = result.chunks[0].text
    assert "a.b@corp.io" not in body and "555" not in body and "x.dev" not in body
    assert "[email]" in body and "[phone]" in body and "[link]" in body
    assert result.chunks[0].metadata["redactions"] == {"email": 1, "url": 1, "phone": 1}


def test_redaction_leaves_ordinary_numbers_alone():
    text, counts = redact_contact_details("Improved latency by 35% across 120 services in 2021")
    assert counts == {} and "120" in text and "2021" in text


@pytest.mark.parametrize("value", [None, "", "   \n\t  \n"])
def test_empty_documents_produce_no_chunks(value):
    result = chunk(value)
    assert result.chunks == []


def test_text_without_headings_is_kept_as_one_other_section():
    result = chunk("Worked on payments. Led a small team. Shipped a mobile app.")
    assert [c.section for c in result.chunks] == [Section.OTHER]


def test_malformed_input_does_not_crash():
    weird = "\x00\x00SKILLS\r\n\r\n\t\t:::\n" + "é" * 5000 + "\nEDUCATION:\n"
    result = chunk(weird, size=300, overlap=30)
    assert all(len(c.text) <= 300 for c in result.chunks)
    assert result.chunks  # the long unbroken line was split, not dropped


def test_heading_variants_are_recognised():
    sections = [
        s for s, _ in split_sections("Work Experience:\nx\nSkills & Technologies\ny\nPROFILE\nz")
    ]
    assert sections == [Section.EXPERIENCE, Section.SKILLS, Section.SUMMARY]


def test_every_chunk_respects_the_size_limit():
    text = "EXPERIENCE\n" + " ".join(
        f"Delivered feature number {i} for customers." for i in range(80)
    )
    result = chunk(text, size=300, overlap=60)
    assert len(result.chunks) > 3
    assert all(len(c.text) <= 300 for c in result.chunks)


def test_chunks_do_not_cut_sentences():
    sentences = [f"Delivered feature number {i} for customers." for i in range(50)]
    result = chunk("EXPERIENCE\n" + " ".join(sentences), size=300, overlap=60)
    for c in result.chunks:
        body = c.text.split("\n", 1)[1]
        for line in body.split("\n"):
            assert line in sentences


def test_consecutive_chunks_overlap_by_whole_sentences():
    sentences = [f"Delivered feature number {i} for customers." for i in range(50)]
    result = chunk("EXPERIENCE\n" + " ".join(sentences), size=300, overlap=60)
    first = result.chunks[0].text.split("\n")[1:]
    second = result.chunks[1].text.split("\n")[1:]
    assert first[-1] == second[0]  # the last sentence is repeated
    assert len(" ".join(second[:1])) <= 60


def test_zero_overlap_repeats_nothing():
    sentences = [f"Delivered feature number {i} for customers." for i in range(50)]
    result = chunk("EXPERIENCE\n" + " ".join(sentences), size=300, overlap=0)
    seen = [line for c in result.chunks for line in c.text.split("\n")[1:]]
    assert len(seen) == len(set(seen))


def test_single_oversized_sentence_is_split_at_whitespace():
    result = chunk("SKILLS\n" + "word " * 400, size=200, overlap=0)
    assert len(result.chunks) > 1
    assert all(len(c.text) <= 200 for c in result.chunks)


def test_duplicate_chunks_are_dropped_and_counted():
    text = "SKILLS\nPython\nPROJECTS\nA\nSKILLS\nPython\n"
    result = chunk(text)
    texts = [c.text for c in result.chunks]
    assert texts.count("Skills\nPython") == 1
    assert result.duplicates_dropped == 1
    assert [c.index for c in result.chunks] == list(range(len(result.chunks)))


def test_chunking_is_deterministic_and_hashes_the_embedded_text():
    a, b = chunk(FULL_RESUME_TEXT), chunk(FULL_RESUME_TEXT)
    assert [c.content_hash for c in a.chunks] == [c.content_hash for c in b.chunks]
    assert all(c.content_hash == sha256_hex(c.text) for c in a.chunks)
    assert a.source_hash == b.source_hash


def test_metadata_records_section_and_position():
    meta = chunk(FULL_RESUME_TEXT).chunks[1].metadata
    assert meta["section"] == "skills" and meta["section_chunk"] == 0 and meta["chars"] > 0


def test_config_version_changes_with_settings():
    assert ChunkingConfig(800, 100).version != ChunkingConfig(600, 100).version


@pytest.mark.parametrize("size,overlap", [(10, 0), (300, -1), (300, 150), (300, 400)])
def test_invalid_config_is_rejected(size, overlap):
    with pytest.raises(ValueError):
        ChunkingConfig(size, overlap)


def test_headingless_resume_drops_name_and_contact_lines():
    text = "Jane Doe\njane@example.com\n+1 555 987 6543\nBackend engineer who built payment APIs."
    result = chunk(text)
    assert [c.section for c in result.chunks] == [Section.OTHER]
    assert "Jane" not in result.chunks[0].text and "example.com" not in result.chunks[0].text
    assert "payment APIs" in result.chunks[0].text


def test_headingless_contact_only_text_has_nothing_to_embed():
    assert chunk("Jane Doe\njane@example.com\n+1 555 987 6543\n").chunks == []
