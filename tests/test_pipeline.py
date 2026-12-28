"""Pipeline tests: quick mode, retries, deep checkpoint/resume, workspace isolation.

Fake search and scraper objects live only inside tests.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from agent.pipeline import Pipeline, default_target_count, validate_target_count
from agent.scraper import canonicalize_url
from app.config import Settings
from app.schemas import (
    ApplicantProfile,
    FetchedPage,
    FundingType,
    ScrapeJobStatus,
    ScrapeMode,
    SearchResult,
    UserStatus,
)
from db.repository import Repository, make_engine

PROFILE = ApplicantProfile(
    first_choice={"field": "Computer Science", "degree": "Master's", "country": "United States"},
    second_choice={"field": "Data Science", "degree": "Master's", "country": "Canada"},
    gpa=3.7,
    gpa_scale=4.0,
    countries=["United States"],
    funding_need=FundingType.FULL,
    target_min=5,
    target_max=12,
)


def _setup(tmp_path: Path, *, results_per_query: int = 20) -> tuple[Repository, Settings, str]:
    url = f"sqlite:///{tmp_path / 'pipeline.db'}"
    repo = Repository(make_engine(url))
    repo.init_db()
    workspace = repo.get_or_create_workspace("pipeline@example.com")
    settings = Settings(
        database_url=url,
        pipeline_search_results_per_query=results_per_query,
        pipeline_search_concurrency=2,
        pipeline_max_retries=1,
        pipeline_retry_backoff_seconds=0.0,
        scraper_domain_delay_seconds=0.0,
        ml_auto_rescore=False,
    )
    return repo, settings, workspace.id


def _url(index: int) -> str:
    return f"https://example{index}.edu/scholarships"


def _page(index: int, *, deadline: str = "15 January 2027") -> FetchedPage:
    text = (
        f"Graduate Scholarships {index}\n"
        f"Admission deadline: {deadline}.\n"
        "Applicants must submit official transcripts and a personal statement.\n"
        "The scholarship provides full funding for selected candidates.\n"
    )
    return FetchedPage(
        url=_url(index),
        final_url=_url(index),
        status_code=200,
        content_type="text/html",
        title=f"Graduate Scholarship {index} | Example University {index}",
        site_name=f"Example University {index}",
        text=text,
        fetched_at=datetime(2026, 6, 1, tzinfo=UTC),
    )


def _search_results(indices: list[int]) -> list[SearchResult]:
    return [
        SearchResult(
            title=f"Graduate Scholarship {index} | Example University {index}",
            url=_url(index),
            provider="fake",
        )
        for index in indices
    ]


class FakeSearch:
    def __init__(self, results: list[SearchResult]) -> None:
        self.results = results
        self.queries: list[str] = []

    async def search(self, query: str, max_results: int = 10) -> list[SearchResult]:
        self.queries.append(query)
        return self.results[:max_results]


class FakeScraper:
    def __init__(
        self, pages: dict[str, FetchedPage], *, block_after: int | None = None
    ) -> None:
        self.pages = {canonicalize_url(url): page for url, page in pages.items()}
        self.block_after = block_after
        self.fetch_count = 0
        self.blocked = asyncio.Event()

    async def fetch(self, url: str) -> FetchedPage:
        if self.block_after is not None and self.fetch_count >= self.block_after:
            self.blocked.set()
            await asyncio.sleep(60)
        self.fetch_count += 1
        page = self.pages.get(canonicalize_url(url))
        if page is None:
            return FetchedPage(url=url, error="HTTP 404")
        return page


def test_target_count_validation_and_defaults() -> None:
    assert validate_target_count(ScrapeMode.QUICK, 3) == 3
    assert validate_target_count(ScrapeMode.QUICK, 10) == 10
    assert validate_target_count(ScrapeMode.DEEP, 11) == 11
    assert validate_target_count(ScrapeMode.DEEP, 150) == 150
    with pytest.raises(ValueError):
        validate_target_count(ScrapeMode.QUICK, 11)
    with pytest.raises(ValueError):
        validate_target_count(ScrapeMode.DEEP, 5)
    assert default_target_count(PROFILE, ScrapeMode.QUICK) == 10
    assert default_target_count(PROFILE, ScrapeMode.DEEP) == 12


async def test_quick_mode_saves_only_evidence_grounded_programs(tmp_path: Path) -> None:
    repo, settings, workspace_id = _setup(tmp_path)
    indices = [1, 2, 3, 4, 5]
    pages = {_url(i): _page(i) for i in indices}
    search = FakeSearch(_search_results(indices))
    scraper = FakeScraper(pages)
    pipeline = Pipeline(repo, settings=settings, search_provider=search, scraper=scraper)
    repo.upsert_profile(workspace_id, PROFILE)

    job = pipeline.create_job(workspace_id, PROFILE, ScrapeMode.QUICK, target_count=3)
    done = await pipeline.run_job(job.id)

    assert done.status == ScrapeJobStatus.COMPLETED.value
    assert done.completed_count == 3
    assert done.target_count == 3
    rows = repo.list_workspace_programs(workspace_id)
    assert len(rows) == 3
    for row in rows:
        assert row["source_url"].startswith("https://example")
        assert row["canonical_url"].startswith("https://example")
        assert row["scraped_at"] is not None
        assert row["evidence_snippet"]
        assert row["admission_deadline"] is not None
        # ML scoring and risk tiers are Slice 3; nothing fake is written here.
        assert row["fit_score"] is None
        assert row["risk_tier"] is None
        assert row["rank_position"] is None

    stages = [event["stage"] for event in done.trace_log_json]
    for stage in ("job", "plan", "search", "candidates", "queue", "fetch", "save"):
        assert stage in stages
    assert search.queries
    assert scraper.fetch_count == 3


async def test_failed_and_rejected_urls_are_logged_and_skipped(tmp_path: Path) -> None:
    repo, settings, workspace_id = _setup(tmp_path)
    indices = [1, 2, 3, 4, 5]
    pages = {_url(i): _page(i) for i in (3, 4, 5)}
    pages[_url(1)] = FetchedPage(url=_url(1), error="HTTP 503")
    pages[_url(2)] = FetchedPage(
        url=_url(2),
        final_url=_url(2),
        status_code=200,
        content_type="text/html",
        title="No dates here | Example University 2",
        site_name="Example University 2",
        text="Welcome to our department. We offer several programs and courses.",
        fetched_at=datetime(2026, 6, 1, tzinfo=UTC),
    )
    search = FakeSearch(_search_results(indices))
    scraper = FakeScraper(pages)
    pipeline = Pipeline(repo, settings=settings, search_provider=search, scraper=scraper)
    repo.upsert_profile(workspace_id, PROFILE)

    job = pipeline.create_job(workspace_id, PROFILE, ScrapeMode.QUICK, target_count=3)
    done = await pipeline.run_job(job.id)

    assert done.status == ScrapeJobStatus.COMPLETED.value
    assert done.completed_count == 3
    rows = repo.list_workspace_programs(workspace_id)
    assert {row["canonical_url"] for row in rows} == {_url(3), _url(4), _url(5)}

    warnings = [e["message"] for e in done.trace_log_json if e["level"] == "warning"]
    assert any("HTTP 503" in message for message in warnings)
    assert any("Retrying" in message for message in warnings)
    assert any("Rejected" in message for message in warnings)
    # First URL is fetched twice (initial attempt + one retry), then skipped.
    assert scraper.fetch_count >= 6


async def test_deep_mode_checkpoints_and_resumes_without_repeating_work(tmp_path: Path) -> None:
    repo, settings, workspace_id = _setup(tmp_path)
    repo.upsert_profile(workspace_id, PROFILE)
    indices = list(range(1, 16))
    pages = {_url(i): _page(i) for i in indices}
    results = _search_results(indices)

    blocking_scraper = FakeScraper(pages, block_after=2)
    pipeline = Pipeline(
        repo,
        settings=settings,
        search_provider=FakeSearch(results),
        scraper=blocking_scraper,
    )
    job = pipeline.create_job(workspace_id, PROFILE, ScrapeMode.DEEP, target_count=12)
    task = asyncio.create_task(pipeline.run_job(job.id))
    await asyncio.wait_for(blocking_scraper.blocked.wait(), timeout=5)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    interrupted = repo.get_scrape_job(job.id)
    assert interrupted is not None
    assert interrupted.status == ScrapeJobStatus.QUEUED.value
    assert interrupted.completed_count == 2
    messages = [event["message"] for event in interrupted.trace_log_json]
    assert any("interrupted" in message.lower() for message in messages)
    assert len(repo.list_workspace_programs(workspace_id)) == 2

    resume_search = FakeSearch(results)
    resume_scraper = FakeScraper(pages)
    resumed_pipeline = Pipeline(
        repo,
        settings=settings,
        search_provider=resume_search,
        scraper=resume_scraper,
    )
    done = await resumed_pipeline.run_job(job.id)

    assert done.status == ScrapeJobStatus.COMPLETED.value
    assert done.completed_count == 12
    assert resume_search.queries == []  # candidates were restored from the checkpoint
    assert resume_scraper.fetch_count == 10
    rows = repo.list_workspace_programs(workspace_id)
    assert len(rows) == 12
    assert len({row["canonical_url"] for row in rows}) == 12


async def test_workspace_overrides_survive_pipeline_rescrape(tmp_path: Path) -> None:
    repo, settings, workspace_a = _setup(tmp_path)
    workspace_b = repo.get_or_create_workspace("second@example.com").id
    repo.upsert_profile(workspace_a, PROFILE)
    repo.upsert_profile(workspace_b, PROFILE)
    indices = [1, 2, 3]
    pages = {_url(i): _page(i) for i in indices}

    pipeline_a = Pipeline(
        repo,
        settings=settings,
        search_provider=FakeSearch(_search_results(indices)),
        scraper=FakeScraper(pages),
    )
    job_a = pipeline_a.create_job(workspace_a, PROFILE, ScrapeMode.QUICK, target_count=3)
    done_a = await pipeline_a.run_job(job_a.id)
    assert done_a.status == ScrapeJobStatus.COMPLETED.value
    row_a = repo.list_workspace_programs(workspace_a)[0]
    program_id = row_a["program_id"]
    assert row_a["admission_deadline"] == date(2027, 1, 15)
    repo.update_workspace_program(
        workspace_a,
        program_id,
        user_status=UserStatus.SHORTLIST,
        manual_overrides={"admission_deadline": "2027-02-01"},
    )

    updated_pages = {_url(i): _page(i, deadline="20 January 2027") for i in indices}
    pipeline_b = Pipeline(
        repo,
        settings=settings,
        search_provider=FakeSearch(_search_results(indices)),
        scraper=FakeScraper(updated_pages),
    )
    job_b = pipeline_b.create_job(workspace_b, PROFILE, ScrapeMode.QUICK, target_count=3)
    done_b = await pipeline_b.run_job(job_b.id)
    assert done_b.status == ScrapeJobStatus.COMPLETED.value
    saved_events = [e for e in done_b.trace_log_json if e["stage"] == "save"]
    assert saved_events
    assert all(event["data"]["change_events"] >= 1 for event in saved_events)

    effective_a = repo.get_effective_program(workspace_a, program_id)
    effective_b = repo.get_effective_program(workspace_b, program_id)
    assert effective_a is not None and effective_b is not None
    # Workspace A keeps its manual override and status; the shared program is updated.
    assert effective_a["admission_deadline"] == "2027-02-01"
    assert effective_a["manual_overrides"] == {"admission_deadline": "2027-02-01"}
    assert effective_a["user_status"] == "shortlist"
    assert effective_b["admission_deadline"] == date(2027, 1, 20)
    assert effective_b["manual_overrides"] == {}
    assert effective_b["user_status"] == "maybe"
