"""Unified job runner for Quick Live Mode (3-10 programs) and Deep Campaign Mode (11-150).

Both modes use the same engine:
    plan queries -> search -> fetch -> evidence-grounded extract -> save -> checkpoint

Every step is appended to ``scrape_jobs.trace_log_json`` so the API can stream a
live trace and a restarted job can resume from its saved checkpoint.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from typing import Any

from agent.extractor import derive_name_hints, extract_record
from agent.planner import plan_queries
from agent.scraper import Scraper, canonicalize_url
from agent.search import SearchError, SearchProvider, get_search_provider
from app.config import Settings, get_settings
from app.schemas import (
    ApplicantProfile,
    ConfidenceLabel,
    FetchedPage,
    ScrapeJobStatus,
    ScrapeMode,
)
from db.models import ScrapeJobRow
from db.repository import Repository
from ml.confidence_model import classify_extraction, load_artifact
from ml.service import MLService

QUICK_RANGE = (3, 10)
DEEP_RANGE = (11, 150)

TERMINAL_STATUSES: frozenset[str] = frozenset(
    {ScrapeJobStatus.COMPLETED.value, ScrapeJobStatus.PARTIAL.value, ScrapeJobStatus.FAILED.value}
)


@dataclass
class Candidate:
    """One search hit queued for fetch and extraction."""

    url: str
    title: str = ""
    snippet: str = ""
    tier: int = 1
    country: str = ""
    query: str = ""


@dataclass
class _JobState:
    job_id: str
    workspace_id: str
    completed_count: int
    target_count: int
    trace: list[dict[str, Any]]
    seq: int


def target_range(mode: ScrapeMode) -> tuple[int, int]:
    return QUICK_RANGE if mode == ScrapeMode.QUICK else DEEP_RANGE


def validate_target_count(mode: ScrapeMode, target_count: int) -> int:
    low, high = target_range(mode)
    if not low <= target_count <= high:
        raise ValueError(
            f"{mode.value} mode needs target_count between {low} and {high}, got {target_count}"
        )
    return target_count


def default_target_count(profile: ApplicantProfile, mode: ScrapeMode) -> int:
    low, high = target_range(mode)
    return max(low, min(profile.target_max, high))


def _iso(value: date | None) -> str | None:
    return value.isoformat() if value is not None else None


def _is_retryable(error: str | None) -> bool:
    if not error:
        return False
    lowered = error.lower()
    if "robots" in lowered:
        return False
    return "http error" in lowered or "http 429" in lowered or "http 5" in lowered


class Pipeline:
    """Runs scrape jobs with live trace events and per-program checkpoints."""

    def __init__(
        self,
        repo: Repository,
        *,
        settings: Settings | None = None,
        search_provider: SearchProvider | None = None,
        scraper: Scraper | None = None,
        ml_service: MLService | None = None,
    ) -> None:
        self.repo = repo
        self.settings = settings or get_settings()
        self._search = search_provider
        self._scraper = scraper
        self._ml_service = ml_service
        self._running: set[str] = set()

    def create_job(
        self,
        workspace_id: str,
        profile: ApplicantProfile,
        mode: ScrapeMode,
        target_count: int | None = None,
    ) -> ScrapeJobRow:
        """Validate the target count and create a persistent job row."""
        count = (
            default_target_count(profile, mode)
            if target_count is None
            else validate_target_count(mode, target_count)
        )
        return self.repo.create_scrape_job(workspace_id, mode, target_count=count)

    def _get_search(self) -> SearchProvider:
        return self._search or get_search_provider(self.settings)

    async def _emit(
        self,
        state: _JobState,
        stage: str,
        level: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        state.seq += 1
        event: dict[str, Any] = {
            "seq": state.seq,
            "ts": datetime.now(UTC).isoformat(),
            "stage": stage,
            "level": level,
            "message": message,
            "data": data or {},
        }
        state.trace.append(event)
        self.repo.update_scrape_job(
            state.job_id,
            completed_count=state.completed_count,
            trace_log=state.trace,
        )

    def _set_status(self, state: _JobState, status: ScrapeJobStatus) -> None:
        self.repo.update_scrape_job(
            state.job_id,
            status=status,
            completed_count=state.completed_count,
            trace_log=state.trace,
        )

    async def run_job(self, job_id: str) -> ScrapeJobRow:
        """Run or resume one job. Safe to call again after interruption."""
        if job_id in self._running:
            job = self.repo.get_scrape_job(job_id)
            if job is None:
                raise LookupError(f"Scrape job {job_id} not found")
            return job
        self._running.add(job_id)
        try:
            return await self._run(job_id)
        finally:
            self._running.discard(job_id)

    async def _run(self, job_id: str) -> ScrapeJobRow:
        job = self.repo.get_scrape_job(job_id)
        if job is None:
            raise LookupError(f"Scrape job {job_id} not found")
        if job.status in TERMINAL_STATUSES:
            return job

        state = _JobState(
            job_id=job.id,
            workspace_id=job.workspace_id,
            completed_count=job.completed_count,
            target_count=job.target_count,
            trace=list(job.trace_log_json or []),
            seq=len(job.trace_log_json or []),
        )
        mode = ScrapeMode(job.mode)
        resumed = bool(state.trace)

        if self.repo.get_workspace(state.workspace_id) is None:
            await self._emit(state, "job", "error", "Workspace not found", {})
            self._set_status(state, ScrapeJobStatus.FAILED)
            return self._reload(state.job_id)

        profile_row = self.repo.get_latest_profile(state.workspace_id)
        if profile_row is None:
            await self._emit(
                state, "job", "error", "No applicant profile found. Finish the profiler chat first."
            )
            self._set_status(state, ScrapeJobStatus.FAILED)
            return self._reload(state.job_id)
        try:
            profile = ApplicantProfile.model_validate(profile_row.structured_json or {})
        except ValueError as exc:
            await self._emit(state, "job", "error", f"Stored profile is invalid: {exc}")
            self._set_status(state, ScrapeJobStatus.FAILED)
            return self._reload(state.job_id)

        if resumed:
            await self._emit(
                state,
                "job",
                "info",
                f"Resuming {mode.value} job: {state.completed_count}/{state.target_count} "
                "programs already saved",
                {
                    "mode": mode.value,
                    "completed_count": state.completed_count,
                    "target_count": state.target_count,
                },
            )
        else:
            await self._emit(
                state,
                "job",
                "info",
                f"Starting {mode.value} job for {state.target_count} programs",
                {"mode": mode.value, "target_count": state.target_count},
            )
        self._set_status(state, ScrapeJobStatus.RUNNING)

        try:
            candidates = self._load_saved_candidates(state)
            if candidates is None:
                candidates = await self._plan_and_search(state, profile)
            await self._process_candidates(state, candidates)
        except asyncio.CancelledError:
            await self._emit(
                state,
                "job",
                "warning",
                "Job interrupted; progress was saved and the job can resume",
                {"completed_count": state.completed_count, "target_count": state.target_count},
            )
            self._set_status(state, ScrapeJobStatus.QUEUED)
            raise
        except Exception as exc:  # last-resort guard so a job never hangs "running"
            await self._emit(state, "job", "error", f"Job failed: {exc}", {"error": str(exc)})
            self._set_status(state, ScrapeJobStatus.FAILED)
            return self._reload(state.job_id)

        await self._rescore(state)
        return self._finish(state)

    async def _rescore(self, state: _JobState) -> None:
        """Score fit, deadline risk and ranks after the job collects programs."""
        if not self.settings.ml_auto_rescore:
            return
        if self.repo.get_latest_profile(state.workspace_id) is None:
            return
        service = self._ml_service or MLService(self.repo, settings=self.settings)
        try:
            summary = await asyncio.to_thread(service.rescore_workspace, state.workspace_id)
        except Exception as exc:  # scoring must never fail a finished scrape job
            await self._emit(
                state,
                "score",
                "warning",
                f"Scoring skipped: {exc}",
                {"error": str(exc)},
            )
            return
        await self._emit(
            state,
            "score",
            "info",
            f"Scored & clustered {summary['scored']} programs",
            {
                "scored": summary["scored"],
                "risk_counts": summary["risk_counts"],
                "bottleneck_weeks": len(summary["bottleneck_weeks"]),
                "feedback_fitted": summary["feedback"]["fitted"],
            },
        )

    def _reload(self, job_id: str) -> ScrapeJobRow:
        job = self.repo.get_scrape_job(job_id)
        if job is None:
            raise LookupError(f"Scrape job {job_id} not found")
        return job

    def _finish(self, state: _JobState) -> ScrapeJobRow:
        if state.completed_count >= state.target_count:
            status = ScrapeJobStatus.COMPLETED
            level = "info"
        elif state.completed_count > 0:
            status = ScrapeJobStatus.PARTIAL
            level = "warning"
        else:
            status = ScrapeJobStatus.FAILED
            level = "error"
        message = (
            f"Job finished: {state.completed_count}/{state.target_count} programs saved"
            f" ({status.value})"
        )
        state.seq += 1
        state.trace.append(
            {
                "seq": state.seq,
                "ts": datetime.now(UTC).isoformat(),
                "stage": "job",
                "level": level,
                "message": message,
                "data": {
                    "status": status.value,
                    "completed_count": state.completed_count,
                    "target_count": state.target_count,
                },
            }
        )
        self.repo.update_scrape_job(
            state.job_id,
            status=status,
            completed_count=state.completed_count,
            trace_log=state.trace,
        )
        return self._reload(state.job_id)

    @staticmethod
    def _load_saved_candidates(state: _JobState) -> list[Candidate] | None:
        """Return candidate URLs saved by an earlier run so a resume skips search."""
        for event in reversed(state.trace):
            if event.get("stage") != "candidates":
                continue
            items = event.get("data", {}).get("items")
            if isinstance(items, list):
                try:
                    return [Candidate(**item) for item in items if isinstance(item, dict)]
                except TypeError:
                    return None
        return None

    async def _plan_and_search(
        self, state: _JobState, profile: ApplicantProfile
    ) -> list[Candidate]:
        queries = plan_queries(profile, settings=self.settings)
        await self._emit(
            state,
            "plan",
            "info",
            f"Planned {len(queries)} search queries",
            {
                "queries": [
                    {"query": q.query, "tier": q.tier, "kind": q.source_kind}
                    for q in queries
                ]
            },
        )
        if not queries:
            return []
        search = self._get_search()
        semaphore = asyncio.Semaphore(self.settings.pipeline_search_concurrency)

        async def run_query(index: int, query_text: str, max_results: int) -> list[Any]:
            async with semaphore:
                try:
                    results = await search.search(query_text, max_results=max_results)
                except SearchError as exc:
                    await self._emit(
                        state,
                        "search",
                        "warning",
                        f"Search failed: {query_text}: {exc}",
                        {"query": query_text, "error": str(exc)},
                    )
                    return []
                except Exception as exc:  # provider-specific errors must not kill the job
                    await self._emit(
                        state,
                        "search",
                        "warning",
                        f"Search failed: {query_text}: {exc}",
                        {"query": query_text, "error": str(exc)},
                    )
                    return []
            await self._emit(
                state,
                "search",
                "info",
                f"Query {index + 1}/{len(queries)} returned {len(results)} results: {query_text}",
                {"query": query_text, "count": len(results)},
            )
            return list(results)

        gathered = await asyncio.gather(
            *(
                run_query(index, q.query, q.max_results)
                for index, q in enumerate(queries)
            )
        )

        seen: set[str] = set()
        candidates: list[Candidate] = []
        for planned, items in zip(queries, gathered, strict=True):
            for item in items:
                url = str(getattr(item, "url", "")).strip()
                if not url.lower().startswith(("http://", "https://")):
                    continue
                canonical = canonicalize_url(url)
                if canonical in seen:
                    continue
                seen.add(canonical)
                candidates.append(
                    Candidate(
                        url=canonical,
                        title=str(getattr(item, "title", "") or "")[:300],
                        snippet=str(getattr(item, "snippet", "") or "")[:300],
                        tier=planned.tier,
                        country=planned.country,
                        query=planned.query,
                    )
                )
        await self._emit(
            state,
            "candidates",
            "info",
            f"Found {len(candidates)} candidate URLs",
            {"items": [asdict(candidate) for candidate in candidates]},
        )
        return candidates

    async def _process_candidates(
        self, state: _JobState, candidates: list[Candidate]
    ) -> None:
        existing = {
            canonicalize_url(row["canonical_url"])
            for row in self.repo.list_workspace_programs(state.workspace_id)
        }
        pending = [c for c in candidates if canonicalize_url(c.url) not in existing]
        await self._emit(
            state,
            "queue",
            "info",
            f"{len(pending)} new candidates to process ({len(existing)} already in workspace)",
            {"pending": len(pending), "already_in_workspace": len(existing)},
        )
        if not pending or state.completed_count >= state.target_count:
            return

        own_scraper: Scraper | None = None
        if self._scraper is not None:
            scraper = self._scraper
        else:
            own_scraper = Scraper(self.settings)
            scraper = await own_scraper.__aenter__()
        try:
            for candidate in pending:
                if state.completed_count >= state.target_count:
                    break
                await self._process_candidate(state, scraper, candidate)
        finally:
            if own_scraper is not None:
                await own_scraper.__aexit__(None, None, None)

    async def _fetch_with_retry(
        self, state: _JobState, scraper: Scraper, url: str
    ) -> FetchedPage:
        attempts = self.settings.pipeline_max_retries + 1
        page = FetchedPage(url=url, error="Fetch was never attempted")
        for attempt in range(attempts):
            try:
                page = await scraper.fetch(url)
            except Exception as exc:
                page = FetchedPage(url=url, error=f"Unexpected fetch error: {exc}")
            if page.ok or not _is_retryable(page.error):
                return page
            if attempt < attempts - 1:
                delay = self.settings.pipeline_retry_backoff_seconds * (2**attempt)
                await self._emit(
                    state,
                    "fetch",
                    "warning",
                    f"Retrying {url} in {delay:.1f}s after: {page.error}",
                    {"url": url, "attempt": attempt + 1, "delay_seconds": delay},
                )
                await asyncio.sleep(delay)
        return page

    async def _process_candidate(
        self, state: _JobState, scraper: Scraper, candidate: Candidate
    ) -> None:
        url = candidate.url
        await self._emit(state, "fetch", "info", f"Fetching {url}", {"url": url})
        page = await self._fetch_with_retry(state, scraper, url)
        if not page.ok:
            reason = page.error or "No extractable text"
            await self._emit(
                state,
                "fetch",
                "warning",
                f"Skipped {url}: {reason}",
                {"url": url, "reason": reason, "robots_allowed": page.robots_allowed},
            )
            return

        await self._emit(
            state,
            "fetch",
            "info",
            f"Fetched {url} ({len(page.text)} chars)",
            {
                "url": url,
                "final_url": page.final_url,
                "title": page.title,
                "is_pdf": page.is_pdf,
                "status_code": page.status_code,
            },
        )

        final_url = page.final_url or page.url
        institution_hint, program_hint = derive_name_hints(candidate.title, final_url)
        # Keep the search-result title as an extra hint for PDF pages.
        if page.is_pdf and candidate.title and not program_hint:
            program_hint = candidate.title[:250]
        result = extract_record(
            page, institution_hint=institution_hint, program_hint=program_hint
        )
        if result.record is None:
            reasons = "; ".join(result.reasons) or "no evidence-grounded deadline"
            await self._emit(
                state,
                "extract",
                "warning",
                f"Rejected {url}: {reasons}",
                {"url": url, "reasons": result.reasons},
            )
            return

        updates: dict[str, Any] = {"canonical_url": canonicalize_url(final_url)}
        if not result.record.country and candidate.country:
            updates["country"] = candidate.country
        prediction = classify_extraction(
            page, result, settings=self.settings, bundle=load_artifact(self.settings)
        )
        updates["confidence_label"] = ConfidenceLabel(prediction.label)
        updates["confidence_score"] = prediction.probability
        record = result.record.model_copy(update=updates)
        try:
            program, change_events = self.repo.upsert_program(
                record, workspace_id=state.workspace_id
            )
        except Exception as exc:
            await self._emit(
                state, "save", "error", f"Could not save {url}: {exc}", {"url": url}
            )
            return

        state.completed_count += 1
        await self._emit(
            state,
            "save",
            "info",
            f"Saved: {record.institution} — {record.program_name}",
            {
                "url": url,
                "canonical_url": record.canonical_url,
                "program_id": program.id,
                "institution": record.institution,
                "program_name": record.program_name,
                "degree": record.degree,
                "country": record.country,
                "funding_type": record.funding_type.value,
                "admission_deadline": _iso(record.admission_deadline),
                "funding_deadline": _iso(record.funding_deadline),
                "priority_deadline": _iso(record.priority_deadline),
                "cycle_status": record.cycle_status.value,
                "confidence_label": record.confidence_label.value,
                "confidence_score": record.confidence_score,
                "change_events": len(change_events),
                "completed_count": state.completed_count,
                "target_count": state.target_count,
            },
        )
