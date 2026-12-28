"""Unit tests for evidence-grounded extraction (local fixture text only)."""

from __future__ import annotations

from datetime import UTC, date, datetime

from agent.extractor import enforce_evidence, extract_record, parse_date_match, verify_evidence
from agent.scraper import canonicalize_url
from app.schemas import ConfidenceLabel, CycleStatus, FetchedPage

SAMPLE_TEXT = """Graduate Scholarships 2027
Admission deadline: 15 January 2027.
Funding deadline: 1 March 2027.
Priority deadline: 1 December 2026.
Applicants must submit official transcripts and two recommendation letters.
A personal statement and TOEFL or IELTS scores are required.
The scholarship provides full funding for the selected candidates.
"""


def _page(text: str = SAMPLE_TEXT, url: str = "https://example.edu/scholarships") -> FetchedPage:
    return FetchedPage(
        url=url,
        final_url=url,
        status_code=200,
        content_type="text/html",
        title="Graduate Scholarships 2027 | Example University",
        site_name="Example University",
        text=text,
        fetched_at=datetime(2026, 6, 1, tzinfo=UTC),
    )


def test_deadlines_are_kept_separate_and_evidence_matches() -> None:
    page = _page()
    result = extract_record(page, today=date(2026, 6, 1))
    record = result.record
    assert record is not None
    assert result.evidence_verified is True
    assert record.admission_deadline == date(2027, 1, 15)
    assert record.funding_deadline == date(2027, 3, 1)
    assert record.priority_deadline == date(2026, 12, 1)
    assert record.institution == "Example University"
    assert record.cycle_status == CycleStatus.OPEN
    assert record.confidence_label == ConfidenceLabel.HIGH
    assert verify_evidence(record.evidence_snippet, page.text)
    labels = {item.item for item in record.docs_and_essays}
    assert "Transcripts" in labels
    assert "Personal statement / statement of purpose" in labels


def test_evidence_check_rejects_missing_snippet() -> None:
    page = _page()
    result = extract_record(page, today=date(2026, 6, 1))
    assert result.record is not None
    assert verify_evidence("Deadline: 15 January 2099", page.text) is False
    tampered = result.record.model_copy(update={"evidence_snippet": "invented deadline sentence"})
    checked, reasons = enforce_evidence(tampered, page.text)
    assert checked is None
    assert any("not verbatim" in r for r in reasons)


def test_stale_cycle_label() -> None:
    text = "Application deadline: 15 January 2025.\nThe scholarship offers full funding."
    result = extract_record(_page(text), today=date(2026, 6, 1))
    assert result.record is not None
    assert result.record.admission_deadline == date(2025, 1, 15)
    assert result.record.cycle_status == CycleStatus.STALE
    assert result.record.confidence_label == ConfidenceLabel.STALE


def test_no_deadline_rejects_record() -> None:
    text = "Welcome to our scholarship page. We offer full funding to eligible students."
    result = extract_record(_page(text), today=date(2026, 6, 1))
    assert result.record is None
    assert "No evidence-grounded deadline found" in result.reasons


def test_year_inference_for_date_without_year() -> None:
    text = "Applications close on 15 March. The scholarship provides full funding."
    result = extract_record(_page(text), today=date(2026, 12, 20))
    assert result.record is not None
    assert result.record.admission_deadline == date(2027, 3, 15)


def test_parse_date_forms() -> None:
    from agent.extractor import DATE_PATTERNS

    cases = {
        "January 15, 2027": date(2027, 1, 15),
        "15 Jan 2027": date(2027, 1, 15),
        "2027-03-01": date(2027, 3, 1),
    }
    for text, expected in cases.items():
        parsed = None
        for pattern in DATE_PATTERNS:
            match = pattern.search(text)
            if match:
                parsed = parse_date_match(match)
                if parsed is not None:
                    break
        assert parsed == expected, text


def test_canonicalize_url_normalizes_and_strips_tracking() -> None:
    assert (
        canonicalize_url("https://www.Example.edu/a/b/?utm_source=x&b=2&a=1#frag")
        == "https://example.edu/a/b?a=1&b=2"
    )
    assert canonicalize_url("https://example.edu/") == "https://example.edu/"
