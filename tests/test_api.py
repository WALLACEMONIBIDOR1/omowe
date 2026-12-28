"""API tests: REST endpoints, SSE stream headers/events, override locking."""

from __future__ import annotations

import time
from datetime import UTC, date, datetime
from pathlib import Path

from fastapi.testclient import TestClient

from agent.pipeline import default_target_count, validate_target_count
from agent.profiler import ProfilerAgent
from app.config import Settings
from app.main import create_app
from app.schemas import (
    ConfidenceLabel,
    FundingType,
    ProgramRecord,
    ScrapeJobStatus,
    ScrapeMode,
)
from db.repository import Repository, make_engine
from ml.ranker import HybridFitRanker
from ml.service import MLService


def _fake_embed(texts: list[str]):
    import hashlib
    import re

    import numpy as np

    dims = 16
    matrix = np.zeros((len(texts), dims))
    for row, text in enumerate(texts):
        for token in re.findall(r"[a-z]+", text.lower()):
            bucket = int(hashlib.sha256(token.encode()).hexdigest(), 16) % dims
            matrix[row, bucket] += 1.0
    return matrix


def _make_repo(tmp_path: Path) -> tuple[Repository, Settings]:
    db_url = f"sqlite:///{tmp_path / 'api.db'}"
    repo = Repository(make_engine(db_url))
    repo.init_db()
    settings = Settings(database_url=db_url, pipeline_search_results_per_query=8)
    return repo, settings


async def _fake_completion(messages: object) -> str:
    return (
        '{"reply": "What is your GPA?", "profile": {'
        '"first_choice": {"field": "Data Science", "degree": "Master\'s", "country": "Canada"}, '
        '"countries": ["Canada"], "funding_need": "full", "target_min": 5, "target_max": 8}}'
    )


class FakePipeline:
    """Stores a job and writes a small trace, simulating the real pipeline API."""

    def __init__(self, repo: Repository) -> None:
        self.repo = repo

    def create_job(
        self,
        workspace_id: str,
        profile: object,
        mode: ScrapeMode,
        target_count: int | None = None,
    ) -> object:
        count = (
            default_target_count(profile, mode)  # type: ignore[arg-type]
            if target_count is None
            else target_count
        )
        validate_target_count(mode, count)
        return self.repo.create_scrape_job(workspace_id, mode, target_count=count)

    async def run_job(self, job_id: str) -> None:
        self.repo.update_scrape_job(
            job_id,
            completed_count=1,
            status=ScrapeJobStatus.COMPLETED,
            trace_log=[
                {
                    "seq": 1,
                    "ts": "2026-12-28T10:00:00+00:00",
                    "stage": "job",
                    "level": "info",
                    "message": "Starting quick job",
                    "data": {},
                },
                {
                    "seq": 2,
                    "ts": "2026-12-28T10:00:01+00:00",
                    "stage": "save",
                    "level": "info",
                    "message": "Saved: Example University — Graduate Scholarship",
                    "data": {},
                },
            ],
        )


def _client(tmp_path: Path) -> tuple[TestClient, Repository]:
    repo, settings = _make_repo(tmp_path)
    ml_service = MLService(
        repo,
        settings=settings,
        ranker=HybridFitRanker(settings, embed_fn=_fake_embed),
    )
    app = create_app(
        repo=repo,
        profiler=ProfilerAgent(completion=_fake_completion),
        pipeline=FakePipeline(repo),
        settings=settings,
        ml_service=ml_service,
    )
    return TestClient(app), repo


def _record(url: str, deadline: date = date(2027, 1, 15)) -> ProgramRecord:
    return ProgramRecord(
        source_url=url,
        canonical_url=url,
        institution="Example University",
        program_name="Graduate Scholarship",
        degree="Master's",
        country="United States",
        funding_type=FundingType.FULL,
        admission_deadline=deadline,
        evidence_snippet="Admission deadline: 15 January 2027.",
        confidence_label=ConfidenceLabel.HIGH,
        confidence_score=0.8,
        scraped_at=datetime(2026, 6, 1, tzinfo=UTC),
        snapshot_hash="hash-1",
    )


def _create_workspace(client: TestClient, email: str) -> str:
    response = client.post("/api/workspaces", json={"owner_email": email})
    assert response.status_code == 200
    return response.json()["workspace_id"]


def test_health_workspace_and_profiler_turn(tmp_path: Path) -> None:
    client, _repo = _client(tmp_path)
    with client:
        health = client.get("/health")
        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert "gemini_api_key" not in str(health.json()).lower()

        assert client.post("/api/workspaces", json={"owner_email": "bad"}).status_code == 422
        workspace_id = _create_workspace(client, "Owner@Example.com")

        turn = client.post(
            f"/api/workspaces/{workspace_id}/profiler/turn",
            json={
                "message": "Data Science master's in Canada, fully funded, 5 to 8 programs."
            },
        )
        assert turn.status_code == 200
        data = turn.json()
        assert data["reply"] == "What is your GPA?"
        assert data["profile"]["first_choice"]["field"] == "Data Science"
        assert data["profile"]["funding_need"] == "full"
        assert data["missing_fields"] == ["gpa"]
        assert data["ready"] is False
        assert [m["role"] for m in data["history"]] == ["user", "assistant"]

        state = client.get(f"/api/workspaces/{workspace_id}")
        assert state.status_code == 200
        body = state.json()
        assert body["profile"]["target_min"] == 5
        assert len(body["history"]) == 2
        assert body["missing_fields"] == ["gpa"]


def test_job_creation_validation_and_sse_trace(tmp_path: Path) -> None:
    client, _repo = _client(tmp_path)
    with client:
        workspace_id = _create_workspace(client, "owner@example.com")
        no_profile = client.post(
            "/api/jobs", json={"workspace_id": workspace_id, "mode": "quick", "target_count": 5}
        )
        assert no_profile.status_code == 409

        client.post(
            f"/api/workspaces/{workspace_id}/profiler/turn",
            json={
                "message": "Data Science master's in Canada, full funding, 5 to 8 programs, GPA 3.8"
            },
        )
        bad_quick = client.post(
            "/api/jobs", json={"workspace_id": workspace_id, "mode": "quick", "target_count": 11}
        )
        assert bad_quick.status_code == 422
        bad_deep = client.post(
            "/api/jobs", json={"workspace_id": workspace_id, "mode": "deep", "target_count": 5}
        )
        assert bad_deep.status_code == 422

        created = client.post(
            "/api/jobs", json={"workspace_id": workspace_id, "mode": "quick"}
        )
        assert created.status_code == 202
        job_id = created.json()["id"]
        assert created.json()["target_count"] == 8  # default from profile.target_max

        status = ""
        for _ in range(100):
            job = client.get(f"/api/jobs/{job_id}").json()
            status = job["status"]
            if status in ("completed", "partial", "failed"):
                break
            time.sleep(0.02)
        assert status == "completed"
        assert job["completed_count"] == 1
        assert len(job["trace_log"]) == 2

        listed = client.get(f"/api/workspaces/{workspace_id}/jobs")
        assert listed.status_code == 200
        assert listed.json()[0]["id"] == job_id

        with client.stream("GET", f"/api/jobs/{job_id}/trace") as response:
            assert response.status_code == 200
            assert response.headers["cache-control"] == "no-cache"
            assert response.headers["x-accel-buffering"] == "no"
            assert response.headers["content-type"].startswith("text/event-stream")
            body = "".join(response.iter_text())
        assert "event: trace" in body
        assert "Starting quick job" in body
        assert "event: done" in body
        assert '"status": "completed"' in body

        assert client.get("/api/jobs/does-not-exist").status_code == 404
        assert client.get("/api/jobs/does-not-exist/trace").status_code == 404


def test_patch_overrides_are_validated_and_locked_against_rescrape(tmp_path: Path) -> None:
    client, repo = _client(tmp_path)
    with client:
        workspace_a = _create_workspace(client, "a@example.com")
        workspace_b = _create_workspace(client, "b@example.com")
        record = _record("https://example.edu/scholarships")
        program, _ = repo.upsert_program(record, workspace_id=workspace_a)
        repo.upsert_program(record, workspace_id=workspace_b)
        url = f"/api/workspaces/{workspace_a}/programs/{program.id}"

        bad_key = client.patch(url, json={"manual_overrides": {"source_url": "https://evil.test"}})
        assert bad_key.status_code == 422
        bad_date = client.patch(url, json={"manual_overrides": {"admission_deadline": "next fall"}})
        assert bad_date.status_code == 422
        empty = client.patch(url, json={})
        assert empty.status_code == 422
        assert client.patch(
            f"/api/workspaces/{workspace_b}/programs/missing-id", json={"user_status": "maybe"}
        ).status_code == 404

        patched = client.patch(
            url,
            json={
                "user_status": "shortlist",
                "manual_overrides": {
                    "admission_deadline": "2027-02-01",
                    "institution": "My University",
                },
            },
        )
        assert patched.status_code == 200
        assert patched.json()["user_status"] == "shortlist"
        assert patched.json()["admission_deadline"] == "2027-02-01"
        assert patched.json()["institution"] == "My University"
        assert patched.json()["scraped_values"]["institution"] == "Example University"

        # A re-scrape updates the shared program and logs change events.
        _program2, events = repo.upsert_program(
            _record("https://example.edu/scholarships", deadline=date(2027, 1, 22)),
            workspace_id=workspace_a,
        )
        assert any(event.field_changed == "admission_deadline" for event in events)

        rows_a = client.get(f"/api/workspaces/{workspace_a}/programs").json()
        rows_b = client.get(f"/api/workspaces/{workspace_b}/programs").json()
        assert rows_a[0]["admission_deadline"] == "2027-02-01"
        assert rows_a[0]["institution"] == "My University"
        assert rows_a[0]["user_status"] == "shortlist"
        assert rows_a[0]["scraped_values"]["admission_deadline"] == "2027-01-22"
        assert rows_b[0]["admission_deadline"] == "2027-01-22"
        assert rows_b[0]["manual_overrides"] == {}
        assert rows_b[0]["user_status"] == "maybe"

        # Passing null clears one override and reveals the scraped value again.
        cleared = client.patch(url, json={"manual_overrides": {"admission_deadline": None}})
        assert cleared.status_code == 200
        assert cleared.json()["manual_overrides"] == {"institution": "My University"}
        assert cleared.json()["admission_deadline"] == "2027-01-22"

        assert client.get("/api/workspaces/unknown/programs").status_code == 404
