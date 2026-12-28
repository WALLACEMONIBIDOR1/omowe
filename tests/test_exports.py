"""Export tests: multi-tab .xlsx, .csv, .ics alarms and optional Sheets sync."""

from __future__ import annotations

import csv
import io
from datetime import UTC, date, datetime
from pathlib import Path

from icalendar import Calendar as ICalendar
from openpyxl import load_workbook

from app.config import Settings
from app.schemas import (
    ConfidenceLabel,
    CycleStatus,
    FundingType,
    ProgramRecord,
    UserStatus,
)
from db.repository import Repository, make_engine
from exports.calendar_ics import build_ics, export_workspace_ics
from exports.spreadsheet import (
    PROGRAM_HEADERS,
    TAB_NAMES,
    SpreadsheetError,
    build_csv,
    build_workbook,
    export_workspace_xlsx,
    sync_to_google_sheets,
)

NOW = datetime(2027, 1, 4, 9, 0, tzinfo=UTC)


def _rows() -> list[dict[str, object]]:
    return [
        {
            "program_id": "11111111-1111-1111-1111-111111111111",
            "canonical_url": "https://example.edu/scholarships",
            "source_url": "https://example.edu/scholarships",
            "institution": "Example University",
            "program_name": "Graduate Scholarship",
            "degree": "Master's",
            "country": "United States",
            "funding_type": "full",
            "admission_deadline": date(2027, 1, 8),
            "funding_deadline": date(2027, 2, 1),
            "priority_deadline": date(2027, 1, 20),
            "cycle_status": "open",
            "docs_and_essays": [
                {
                    "item": "Personal statement",
                    "kind": "essay",
                    "required": True,
                    "evidence_snippet": "Submit a personal statement.",
                }
            ],
            "evidence_snippet": "Admission deadline: 8 January 2027.",
            "confidence_label": "High Confidence",
            "confidence_score": 0.9,
            "scraped_at": datetime(2026, 6, 1, tzinfo=UTC),
            "user_status": "shortlist",
            "manual_overrides": {"institution": "My University"},
            "fit_score": 0.75,
            "risk_tier": "Low",
            "recommended_start_date": date(2026, 12, 20),
            "rank_position": 1,
        },
        {
            "program_id": "22222222-2222-2222-2222-222222222222",
            "canonical_url": "https://other.edu/funding",
            "source_url": "https://other.edu/funding",
            "institution": "Other College",
            "program_name": "Research Award",
            "degree": "PhD",
            "country": "Canada",
            "funding_type": "partial",
            "admission_deadline": date(2027, 1, 9),
            "funding_deadline": None,
            "priority_deadline": None,
            "cycle_status": "open",
            "docs_and_essays": [],
            "evidence_snippet": "Deadline: 9 January 2027.",
            "confidence_label": "Verify Manually",
            "confidence_score": 0.5,
            "scraped_at": datetime(2026, 6, 2, tzinfo=UTC),
            "user_status": "maybe",
            "manual_overrides": {},
            "fit_score": 0.5,
            "risk_tier": "Moderate",
            "recommended_start_date": date(2026, 12, 26),
            "rank_position": 2,
        },
    ]


def _record(url: str, deadline: date) -> ProgramRecord:
    return ProgramRecord(
        source_url=url,
        canonical_url=url,
        institution="Example University",
        program_name="Graduate Scholarship",
        degree="Master's",
        country="United States",
        funding_type=FundingType.FULL,
        admission_deadline=deadline,
        funding_deadline=date(2027, 2, 1),
        priority_deadline=date(2027, 1, 20),
        cycle_status=CycleStatus.OPEN,
        docs_and_essays=[
            {
                "item": "Personal statement",
                "kind": "essay",
                "required": True,
                "evidence_snippet": "Submit a personal statement.",
            }
        ],
        evidence_snippet="Admission deadline: 8 January 2027.",
        confidence_label=ConfidenceLabel.HIGH,
        confidence_score=0.9,
        scraped_at=datetime(2026, 6, 1, tzinfo=UTC),
    )


def test_workbook_has_four_tabs_with_expected_content() -> None:
    rows = _rows()
    events = [
        {
            "detected_at": "2027-01-02T10:00:00+00:00",
            "institution": "Example University",
            "program_name": "Graduate Scholarship",
            "field_changed": "admission_deadline",
            "old_value": "2027-01-08",
            "new_value": "2027-01-15",
        }
    ]
    data = build_workbook(rows, change_events=events, generated_at=NOW)
    workbook = load_workbook(io.BytesIO(data))
    assert tuple(workbook.sheetnames) == TAB_NAMES

    programs = workbook["Programs"]
    assert [cell.value for cell in programs[1]] == PROGRAM_HEADERS
    assert programs["F2"].value == "Example University"
    assert programs["D2"].value == "Low"
    assert programs["C2"].value == 0.75
    assert programs.max_row == 3

    risk = workbook["Deadlines & Risk"]
    risk_headers = [cell.value for cell in risk[1]]
    assert risk_headers[:3] == ["Institution", "Program Name", "Deadline Type"]
    deadline_types = [risk.cell(row=row, column=3).value for row in range(2, 5)]
    assert deadline_types == ["Admission", "Admission", "Priority"]
    # Bottleneck weeks table follows the deadline table.
    first_column = [str(cell.value or "") for cell in risk["A"]]
    assert "Week Start" in first_column

    docs = workbook["Essay & Docs Checklist"]
    assert docs["C2"].value == "Personal statement"
    assert docs["D2"].value == "essay"
    assert docs["E2"].value == "Yes"

    changelog = workbook["Change Log"]
    assert changelog["D2"].value == "admission_deadline"
    assert changelog["E2"].value == "2027-01-08"
    assert changelog["F2"].value == "2027-01-15"


def test_csv_matches_programs_columns() -> None:
    text = build_csv(_rows())
    rows = list(csv.reader(io.StringIO(text)))
    assert rows[0] == PROGRAM_HEADERS
    assert len(rows) == 3
    row = dict(zip(PROGRAM_HEADERS, rows[1], strict=True))
    assert row["Institution"] == "Example University"
    assert row["Admission Deadline"] == "2027-01-08"
    assert row["Manual Overrides"] == '{"institution": "My University"}'


def test_workspace_exports_from_repository(tmp_path: Path) -> None:
    repo = Repository(make_engine(f"sqlite:///{tmp_path / 'exports.db'}"))
    repo.init_db()
    workspace = repo.get_or_create_workspace("owner@example.com")
    program, _ = repo.upsert_program(
        _record("https://example.edu/scholarships", date(2027, 1, 8)),
        workspace_id=workspace.id,
        user_status=UserStatus.SHORTLIST,
    )
    data = export_workspace_xlsx(repo, workspace.id, generated_at=NOW)
    workbook = load_workbook(io.BytesIO(data))
    assert tuple(workbook.sheetnames) == TAB_NAMES
    assert workbook["Programs"]["F2"].value == "Example University"

    ics = export_workspace_ics(repo, workspace.id, now=NOW)
    calendar = ICalendar.from_ical(ics)
    events = [component for component in calendar.walk() if component.name == "VEVENT"]
    assert len(events) == 3  # admission, funding and priority deadlines
    assert all(str(program.id) in str(event.get("uid")) for event in events)


def test_ics_shortlist_filter_and_single_program() -> None:
    rows = _rows()
    calendar = ICalendar.from_ical(build_ics(rows, now=NOW))
    events = [component for component in calendar.walk() if component.name == "VEVENT"]
    assert len(events) == 4  # only the shortlisted program, four separate dates
    summaries = {str(event.get("summary")) for event in events}
    assert any("Admission deadline" in summary for summary in summaries)
    assert any("Funding deadline" in summary for summary in summaries)
    assert any("Priority deadline" in summary for summary in summaries)
    assert any("Recommended start date" in summary for summary in summaries)
    assert all("Other College" not in summary for summary in summaries)

    for event in events:
        alarms = [component for component in event.subcomponents if component.name == "VALARM"]
        assert len(alarms) == 3
        days = sorted(alarm.get("trigger").dt.days for alarm in alarms)
        assert days == [-30, -14, -3]
        assert all(str(alarm.get("action")) == "DISPLAY" for alarm in alarms)
        assert isinstance(event.get("dtstart").dt, date)
    raw = build_ics(rows, now=NOW)
    assert "BEGIN:VCALENDAR" in raw
    assert "BEGIN:VALARM" in raw
    assert "TRIGGER:-P30D" in raw
    assert "TRIGGER:-P14D" in raw
    assert "TRIGGER:-P3D" in raw

    single = ICalendar.from_ical(
        build_ics(rows, program_id="22222222-2222-2222-2222-222222222222", now=NOW)
    )
    single_events = [component for component in single.walk() if component.name == "VEVENT"]
    # The single-row export ignores status: admission deadline + recommended start date.
    assert len(single_events) == 2
    single_summaries = {str(event.get("summary")) for event in single_events}
    assert all("Other College" in summary for summary in single_summaries)
    assert any("Admission deadline" in summary for summary in single_summaries)
    assert any("Recommended start date" in summary for summary in single_summaries)

    empty = ICalendar.from_ical(build_ics(rows, statuses=("applied",), now=NOW))
    assert [component for component in empty.walk() if component.name == "VEVENT"] == []


def test_google_sheets_sync_is_optional_and_reports_missing_config() -> None:
    settings = Settings(
        database_url="sqlite:///:memory:",
        google_service_account_file="",
        google_sheets_id="",
    )
    assert settings.google_sheets_configured() is False
    try:
        sync_to_google_sheets(_rows(), settings=settings)
    except SpreadsheetError as exc:
        assert "not configured" in str(exc)
    else:  # pragma: no cover - must raise
        raise AssertionError("expected SpreadsheetError")
