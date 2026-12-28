"""Repository tests: workspace isolation, manual override locking, change events."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from app.schemas import (
    ConfidenceLabel,
    CycleStatus,
    FundingType,
    ProgramRecord,
    ScrapeJobStatus,
    ScrapeMode,
    UserStatus,
)
from db.repository import Repository, make_engine


def _repo(tmp_path: Path) -> Repository:
    engine = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    repo = Repository(engine)
    repo.init_db()
    return repo


def _record(
    url: str = "https://example.edu/scholarships", deadline: date = date(2027, 1, 15)
) -> ProgramRecord:
    return ProgramRecord(
        source_url=url,
        canonical_url=url,
        institution="Example University",
        program_name="Graduate Scholarship",
        degree="Master's",
        country="United States",
        funding_type=FundingType.FULL,
        admission_deadline=deadline,
        funding_deadline=date(2027, 3, 1),
        priority_deadline=None,
        cycle_status=CycleStatus.OPEN,
        evidence_snippet="Admission deadline: 15 January 2027.",
        confidence_label=ConfidenceLabel.HIGH,
        confidence_score=0.8,
        scraped_at=datetime(2026, 6, 1, tzinfo=UTC),
        snapshot_hash="hash-1",
    )


def test_workspace_isolation(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    ws_a = repo.get_or_create_workspace("a@example.com")
    ws_b = repo.get_or_create_workspace("b@example.com")
    program, _ = repo.upsert_program(_record(), workspace_id=ws_a.id)
    repo.upsert_program(_record(), workspace_id=ws_b.id)

    repo.update_workspace_program(
        ws_a.id,
        program.id,
        user_status=UserStatus.SHORTLIST,
        manual_overrides={"admission_deadline": "2027-02-01"},
    )

    a = repo.get_effective_program(ws_a.id, program.id)
    b = repo.get_effective_program(ws_b.id, program.id)
    assert a is not None and b is not None
    assert a["user_status"] == "shortlist"
    assert a["admission_deadline"] == "2027-02-01"
    assert b["user_status"] == "maybe"
    assert b["manual_overrides"] == {}
    assert b["admission_deadline"] == date(2027, 1, 15)
    assert len(repo.list_workspace_programs(ws_a.id)) == 1
    assert len(repo.list_workspace_programs(ws_b.id)) == 1


def test_manual_override_locking_and_change_events(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    ws = repo.get_or_create_workspace("owner@example.com")
    program, events = repo.upsert_program(_record(), workspace_id=ws.id)
    assert events == []

    repo.update_workspace_program(
        ws.id,
        program.id,
        user_status=UserStatus.SHORTLIST,
        manual_overrides={"admission_deadline": "2027-02-01", "note": "keep me"},
    )

    updated = _record(deadline=date(2027, 1, 22)).model_copy(
        update={"snapshot_hash": "hash-2", "funding_deadline": date(2027, 3, 15)}
    )
    program2, events2 = repo.upsert_program(updated, workspace_id=ws.id)
    assert program2.id == program.id
    changed = {e.field_changed for e in events2}
    assert "admission_deadline" in changed
    assert "funding_deadline" in changed

    stored_program = repo.get_program_by_url("https://example.edu/scholarships")
    assert stored_program is not None
    assert stored_program.admission_deadline == date(2027, 1, 22)
    assert len(repo.list_change_events(program.id)) == len(events2)

    effective = repo.get_effective_program(ws.id, program.id)
    assert effective is not None
    # Overrides survive re-scrape and win in the effective view.
    assert effective["manual_overrides"] == {
        "admission_deadline": "2027-02-01",
        "note": "keep me",
    }
    assert effective["admission_deadline"] == "2027-02-01"
    assert effective["funding_deadline"] == date(2027, 3, 15)
    assert effective["user_status"] == "shortlist"


def test_unchanged_rescrape_emits_no_events(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    ws = repo.get_or_create_workspace("owner@example.com")
    repo.upsert_program(_record(), workspace_id=ws.id)
    program = repo.get_program_by_url("https://example.edu/scholarships")
    assert program is not None
    _, events = repo.upsert_program(_record(), workspace_id=ws.id)
    assert events == []


def test_profile_and_scrape_job_crud(tmp_path: Path) -> None:
    from app.schemas import ApplicantProfile

    repo = _repo(tmp_path)
    ws = repo.get_or_create_workspace("owner@example.com")
    profile = ApplicantProfile(
        choices=["Master's"],
        gpa=3.7,
        countries=["United Kingdom"],
        funding_need=FundingType.FULL,
        target_min=5,
        target_max=10,
    )
    row = repo.upsert_profile(ws.id, profile, raw_chat_history=[{"role": "user", "content": "hi"}])
    assert row.structured_json["gpa"] == 3.7

    job = repo.create_scrape_job(ws.id, ScrapeMode.QUICK, target_count=5)
    updated = repo.update_scrape_job(
        job.id,
        completed_count=2,
        status=ScrapeJobStatus.RUNNING,
        trace_log=[{"step": "fetched", "url": "https://example.edu"}],
    )
    assert updated.completed_count == 2
    assert updated.status == "running"
    assert len(updated.trace_log_json) == 1
