"""Change-detection tests: snapshot hashing, diffs and re-check flow."""

from __future__ import annotations

from datetime import UTC, date, datetime
from pathlib import Path

from agent.differ import diff_snapshots, recheck_programs, snapshot_hash
from app.config import Settings
from app.schemas import (
    ConfidenceLabel,
    CycleStatus,
    ExtractionResult,
    FetchedPage,
    FundingType,
    ProgramRecord,
    UserStatus,
)
from db.repository import Repository, make_engine


def _repo(tmp_path: Path) -> Repository:
    repo = Repository(make_engine(f"sqlite:///{tmp_path / 'differ.db'}"))
    repo.init_db()
    return repo


def _record(deadline: date = date(2027, 1, 15)) -> ProgramRecord:
    return ProgramRecord(
        source_url="https://example.edu/scholarships",
        canonical_url="https://example.edu/scholarships",
        institution="Example University",
        program_name="Graduate Scholarship",
        degree="Master's",
        country="United States",
        funding_type=FundingType.FULL,
        admission_deadline=deadline,
        funding_deadline=date(2027, 3, 1),
        cycle_status=CycleStatus.OPEN,
        docs_and_essays=[
            {
                "item": "Personal statement",
                "kind": "essay",
                "required": True,
                "evidence_snippet": "Submit a personal statement.",
            }
        ],
        evidence_snippet="Admission deadline: 15 January 2027.",
        confidence_label=ConfidenceLabel.HIGH,
        confidence_score=0.8,
        scraped_at=datetime(2026, 6, 1, tzinfo=UTC),
        snapshot_hash="hash-1",
    )


class FakeScraper:
    def __init__(self, page: FetchedPage) -> None:
        self.page = page
        self.calls: list[str] = []

    async def fetch(self, url: str) -> FetchedPage:
        self.calls.append(url)
        return self.page


def test_snapshot_hash_is_stable_and_normalized() -> None:
    first = _record()
    second = _record().model_copy(
        update={"institution": "  Example   University ", "degree": "master's"}
    )
    assert snapshot_hash(first) == snapshot_hash(second)
    as_dict = first.model_dump()
    assert snapshot_hash(as_dict) == snapshot_hash(first)


def test_snapshot_hash_changes_with_deadline_and_diff_reports_fields() -> None:
    old = _record()
    new = _record(date(2027, 2, 1)).model_copy(
        update={"cycle_status": CycleStatus.CLOSING_SOON, "funding_type": FundingType.PARTIAL}
    )
    assert snapshot_hash(old) != snapshot_hash(new)
    diffs = diff_snapshots(old, new)
    changed = {item.field_changed: item for item in diffs}
    assert set(changed) == {"admission_deadline", "cycle_status", "funding_type"}
    assert changed["admission_deadline"].old_value == "2027-01-15"
    assert changed["admission_deadline"].new_value == "2027-02-01"
    assert changed["cycle_status"].new_value == "closing_soon"
    assert diff_snapshots(old, _record()) == []


async def test_recheck_logs_changes_and_keeps_manual_overrides(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    workspace = repo.get_or_create_workspace("owner@example.com")
    record = _record()
    program, _ = repo.upsert_program(record, workspace_id=workspace.id)
    repo.update_workspace_program(
        workspace.id,
        program.id,
        user_status=UserStatus.SHORTLIST,
        manual_overrides={"admission_deadline": "2027-03-03"},
    )

    import agent.differ as differ_module

    new_record = _record(date(2027, 2, 1))
    extraction = ExtractionResult(
        source_url=record.source_url, record=new_record, evidence_verified=True
    )
    monkeypatch_calls: list[str] = []

    def fake_extract(page: FetchedPage, **kwargs: object) -> ExtractionResult:
        monkeypatch_calls.append("extract")
        assert kwargs["institution_hint"] == "Example University"
        return extraction

    original = differ_module.extract_record
    differ_module.extract_record = fake_extract  # type: ignore[assignment]
    try:
        page = FetchedPage(
            url=record.source_url,
            final_url=record.source_url,
            status_code=200,
            text="Admission deadline: 1 February 2027.",
        )
        scraper = FakeScraper(page)
        results = await recheck_programs(
            repo,
            settings=Settings(database_url=f"sqlite:///{tmp_path / 'differ.db'}"),
            scraper=scraper,
        )
    finally:
        differ_module.extract_record = original  # type: ignore[assignment]

    assert len(results) == 1
    assert results[0].status == "changed"
    assert [change.field_changed for change in results[0].changes] == ["admission_deadline"]
    assert monkeypatch_calls == ["extract"]
    assert scraper.calls == [record.source_url]

    events = repo.list_change_events(program.id)
    assert any(event.field_changed == "admission_deadline" for event in events)
    effective = repo.get_effective_program(workspace.id, program.id)
    assert effective is not None
    assert effective["admission_deadline"] == "2027-03-03"  # manual override stays locked
    assert effective["user_status"] == "shortlist"
    assert effective["scraped_values"]["admission_deadline"] == date(2027, 2, 1)


async def test_recheck_unchanged_failed_and_dry_run(tmp_path: Path) -> None:
    repo = _repo(tmp_path)
    workspace = repo.get_or_create_workspace("owner@example.com")
    record = _record()
    repo.upsert_program(record, workspace_id=workspace.id)
    settings = Settings(database_url=f"sqlite:///{tmp_path / 'differ.db'}")

    pending = await recheck_programs(repo, settings=settings, dry_run=True)
    assert [item.status for item in pending] == ["pending"]

    import agent.differ as differ_module

    original = differ_module.extract_record
    differ_module.extract_record = lambda page, **kwargs: ExtractionResult(  # type: ignore[assignment]
        source_url=record.source_url, record=record, evidence_verified=True
    )
    try:
        page = FetchedPage(
            url=record.source_url,
            status_code=200,
            text="Admission deadline: 15 January 2027.",
        )
        unchanged = await recheck_programs(repo, settings=settings, scraper=FakeScraper(page))
    finally:
        differ_module.extract_record = original  # type: ignore[assignment]
    assert [item.status for item in unchanged] == ["unchanged"]
    assert repo.list_workspace_change_events(workspace.id) == []

    failed_page = FetchedPage(url=record.source_url, error="HTTP error 503")
    failed = await recheck_programs(repo, settings=settings, scraper=FakeScraper(failed_page))
    assert [item.status for item in failed] == ["failed"]
    assert "503" in (failed[0].error or "")
