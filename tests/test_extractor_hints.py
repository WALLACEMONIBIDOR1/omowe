"""Extractor hint tests: weak names (PDF filenames, bare domains) get fixed."""

from __future__ import annotations

from datetime import UTC, date, datetime

from agent.extractor import derive_name_hints, extract_record, is_weak_name
from app.schemas import FetchedPage

DEADLINE_TEXT = """Graduate funding overview
The application deadline is 15 January 2027.
The scholarship provides full funding for selected candidates.
"""


def _page(
    *,
    url: str,
    title: str,
    site_name: str = "",
    is_pdf: bool = False,
    text: str = DEADLINE_TEXT,
) -> FetchedPage:
    return FetchedPage(
        url=url,
        final_url=url,
        status_code=200,
        content_type="application/pdf" if is_pdf else "text/html",
        is_pdf=is_pdf,
        title=title,
        site_name=site_name,
        text=text,
        fetched_at=datetime(2026, 6, 1, tzinfo=UTC),
    )


def test_weak_name_detection() -> None:
    assert is_weak_name("uow.edu.au")
    assert is_weak_name("2026-2027-fa-dates-and-deadlines.pdf")
    assert is_weak_name("")
    assert not is_weak_name("University of Wollongong")


def test_pdf_filename_and_bare_domain_use_search_hints() -> None:
    page = _page(
        url="https://www.csus.edu/files/2026-2027-fa-dates-and-deadlines.pdf",
        title="2026-2027-fa-dates-and-deadlines.pdf",
        is_pdf=True,
    )
    institution_hint, program_hint = derive_name_hints(
        "Financial Aid Dates and Deadlines | California State University, Sacramento",
        page.url,
    )
    assert institution_hint == "California State University, Sacramento"
    assert program_hint == "Financial Aid Dates and Deadlines"

    result = extract_record(
        page,
        institution_hint=institution_hint,
        program_hint=program_hint,
        today=date(2026, 6, 1),
    )
    record = result.record
    assert record is not None
    assert record.institution == "California State University, Sacramento"
    assert record.program_name == "Financial Aid Dates and Deadlines"
    assert record.admission_deadline == date(2027, 1, 15)


def test_good_page_names_are_not_overridden_by_hints() -> None:
    page = _page(
        url="https://example.edu/scholarships",
        title="Graduate Scholarships 2027 | Example University",
        site_name="Example University",
    )
    result = extract_record(
        page,
        institution_hint="Some Other Site",
        program_hint="Some Other Title",
        today=date(2026, 6, 1),
    )
    assert result.record is not None
    assert result.record.institution == "Example University"
    assert result.record.program_name == "Graduate Scholarships 2027"


def test_derive_hints_falls_back_to_host_without_title() -> None:
    institution_hint, program_hint = derive_name_hints("", "https://www.example.ac.uk/deadlines")
    assert institution_hint == "example.ac.uk"
    assert program_hint is None
