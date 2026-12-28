"""Digest, Gmail SMTP, verification and scheduled-workflow tests."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from agent.pipeline import default_target_count, validate_target_count
from agent.profiler import ProfilerAgent
from app.config import Settings
from app.main import create_app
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
from exports import digest
from ml.ranker import HybridFitRanker
from ml.service import MLService
from scripts.run_scheduled_digest import run_scheduled

NOW = datetime(2027, 1, 4, 9, 0, tzinfo=UTC)  # Monday


def _rows() -> list[dict[str, object]]:
    return [
        {
            "program_id": "p1",
            "institution": "Example University",
            "program_name": "Graduate Scholarship",
            "admission_deadline": date(2027, 1, 8),
            "funding_deadline": date(2027, 2, 1),
            "priority_deadline": date(2027, 1, 20),
            "cycle_status": "open",
            "confidence_label": "High Confidence",
            "risk_tier": "Low",
            "source_url": "https://example.edu/scholarships",
            "user_status": "shortlist",
            "docs_and_essays": [{"item": "Personal statement", "kind": "essay", "required": True}],
        },
        {
            "program_id": "p2",
            "institution": "<script>Evil U</script>",
            "program_name": "Research Award",
            "admission_deadline": date(2027, 1, 9),
            "funding_deadline": None,
            "priority_deadline": None,
            "cycle_status": "closing_soon",
            "confidence_label": "Verify Manually",
            "risk_tier": "High",
            "source_url": "https://other.edu/award",
            "user_status": "shortlist",
            "docs_and_essays": [],
        },
        {
            "program_id": "p3",
            "institution": "Skipped College",
            "program_name": "Ignored Program",
            "admission_deadline": date(2027, 1, 10),
            "cycle_status": "open",
            "confidence_label": "High Confidence",
            "source_url": "https://skip.edu/x",
            "user_status": "skip",
            "docs_and_essays": [],
        },
    ]


def _record(url: str = "https://example.edu/scholarships") -> ProgramRecord:
    return ProgramRecord(
        source_url=url,
        canonical_url=url,
        institution="Example University",
        program_name="Graduate Scholarship",
        degree="Master's",
        country="United States",
        funding_type=FundingType.FULL,
        admission_deadline=date(2027, 1, 8),
        funding_deadline=date(2027, 2, 1),
        priority_deadline=date(2027, 1, 20),
        cycle_status=CycleStatus.OPEN,
        evidence_snippet="Admission deadline: 8 January 2027.",
        confidence_label=ConfidenceLabel.HIGH,
        confidence_score=0.9,
        scraped_at=datetime(2026, 6, 1, tzinfo=UTC),
    )


def test_digest_due_respects_frequency() -> None:
    assert digest.digest_due("daily", None, NOW) is True
    assert digest.digest_due("daily", NOW - timedelta(hours=23), NOW) is False
    assert digest.digest_due("daily", NOW - timedelta(hours=25), NOW) is True
    assert digest.digest_due("bidaily", NOW - timedelta(hours=47), NOW) is False
    assert digest.digest_due("bidaily", NOW - timedelta(hours=49), NOW) is True
    assert digest.digest_due("weekly", NOW - timedelta(days=6), NOW) is False
    assert digest.digest_due("weekly", NOW - timedelta(days=8), NOW) is True


def test_render_digest_html_contains_sections_and_escapes_text() -> None:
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
    body = digest.render_digest_html(
        owner_email="owner@example.com",
        rows=_rows(),
        now=NOW,
        since=NOW - timedelta(days=7),
        change_events=events,
    )
    assert "Omowe Digest" in body
    assert "Upcoming deadlines and days remaining" in body
    assert "Priority deadlines" in body
    assert "Bottleneck and workload risk alerts" in body
    assert "Recent changes on tracked pages" in body
    assert "4 day(s) left" in body  # 2027-01-08 minus 2027-01-04
    assert "Due today" not in body
    assert "&lt;script&gt;Evil U&lt;/script&gt;" in body
    assert "<script>Evil U</script>" not in body
    assert "Skipped College" not in body  # skip rows are left out
    assert "2027-01-15" in body  # change event value shown
    assert "Bottleneck week" in body  # p1 and p2 share the week of 2027-01-04
    assert "admission probabilities" in body


def test_render_digest_html_handles_no_data() -> None:
    body = digest.render_digest_html(owner_email="new@example.com", rows=[], now=NOW)
    assert "No upcoming deadlines found." in body
    assert "No bottleneck weeks" in body
    assert "No changes detected in this period." in body


class FakeSMTP:
    instances: list[FakeSMTP] = []

    def __init__(self, host: str, port: int, timeout: float | None = None) -> None:
        self.host = host
        self.port = port
        self.timeout = timeout
        self.calls: list[tuple[str, object]] = []
        self.message: object | None = None
        FakeSMTP.instances.append(self)

    def __enter__(self) -> FakeSMTP:
        return self

    def __exit__(self, *exc: object) -> None:
        self.calls.append(("quit", None))

    def ehlo(self) -> None:
        self.calls.append(("ehlo", None))

    def starttls(self) -> None:
        self.calls.append(("starttls", None))

    def login(self, user: str, password: str) -> None:
        self.calls.append(("login", (user, password)))

    def send_message(self, message: object) -> None:
        self.calls.append(("send_message", message))
        self.message = message


def _smtp_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "database_url": "sqlite:///:memory:",
        "email_from": "omowe.tester@gmail.com",
        "smtp_host": "smtp.gmail.com",
        "smtp_port": 587,
        "smtp_user": "omowe.tester@gmail.com",
        "smtp_password": "app-password",
        "smtp_timeout_seconds": 20,
    }
    values.update(overrides)
    return Settings(**values)


def test_gmail_smtp_send_uses_starttls_and_login(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeSMTP.instances.clear()
    monkeypatch.setattr(digest.smtplib, "SMTP", FakeSMTP)
    settings = _smtp_settings()
    assert digest.email_configured(settings) is True
    digest.send_html_email(
        "owner@example.com", "Omowe test", "<p>Hello</p>", settings=settings
    )
    assert len(FakeSMTP.instances) == 1
    server = FakeSMTP.instances[0]
    assert (server.host, server.port, server.timeout) == ("smtp.gmail.com", 587, 20)
    names = [name for name, _value in server.calls]
    assert names.index("starttls") > names.index("ehlo")
    assert names.index("login") > names.index("starttls")
    assert names.index("send_message") > names.index("login")
    login_call = dict(server.calls)["login"]
    assert login_call == ("omowe.tester@gmail.com", "app-password")
    message = server.message
    assert message["To"] == "owner@example.com"
    assert message["From"] == "omowe.tester@gmail.com"
    assert message["Subject"] == "Omowe test"
    assert "<p>Hello</p>" in message.get_body(preferencelist=("html",)).get_content()


def test_gmail_send_without_credentials_raises() -> None:
    settings = Settings(database_url="sqlite:///:memory:", email_from="", smtp_user="")
    assert digest.email_configured(settings) is False
    with pytest.raises(digest.DigestError):
        digest.send_html_email("owner@example.com", "Test", "<p>x</p>", settings=settings)
    with pytest.raises(digest.DigestError):
        digest.send_test_digest(
            repo=None,  # type: ignore[arg-type]
            workspace=type(
                "Ws",
                (),
                {"email_verified": False, "owner_email": "owner@example.com"},
            )(),
            sender=lambda *args: None,
        )


def _fake_embed(texts: list[str]):
    import numpy as np

    dims = 16
    matrix = np.zeros((len(texts), dims))
    for row, text in enumerate(texts):
        for token in re.findall(r"[a-z]+", text.lower()):
            bucket = int(hashlib.sha256(token.encode()).hexdigest(), 16) % dims
            matrix[row, bucket] += 1.0
    return matrix


async def _fake_completion(messages: object) -> str:
    return '{"reply": "Got it.", "profile": {"countries": ["United States"]}}'


class FakePipeline:
    def __init__(self, repo: Repository) -> None:
        self.repo = repo

    def create_job(
        self, workspace_id: str, profile: object, mode: ScrapeMode, target_count: int | None = None
    ) -> object:
        count = (
            default_target_count(profile, mode)  # type: ignore[arg-type]
            if target_count is None
            else target_count
        )
        validate_target_count(mode, count)
        return self.repo.create_scrape_job(workspace_id, mode, target_count=count)

    async def run_job(self, job_id: str) -> None:
        self.repo.update_scrape_job(job_id, status=ScrapeJobStatus.COMPLETED)


def _client(tmp_path: Path, settings: Settings | None = None):
    db_url = f"sqlite:///{tmp_path / 'digest.db'}"
    settings = settings or _smtp_settings(database_url=db_url)
    repo = Repository(make_engine(db_url))
    repo.init_db()
    sent: list[tuple[str, str, str]] = []

    def fake_sender(to_email: str, subject: str, html_body: str) -> None:
        sent.append((to_email, subject, html_body))

    ml_service = MLService(
        repo, settings=settings, ranker=HybridFitRanker(settings, embed_fn=_fake_embed)
    )
    app = create_app(
        repo=repo,
        profiler=ProfilerAgent(completion=_fake_completion),
        pipeline=FakePipeline(repo),
        settings=settings,
        ml_service=ml_service,
        send_email=fake_sender,
    )
    return TestClient(app), repo, sent, settings


def _seed_program(repo: Repository, email: str = "owner@example.com") -> tuple[str, str]:
    workspace = repo.get_or_create_workspace(email)
    program, _ = repo.upsert_program(
        _record(), workspace_id=workspace.id, user_status=UserStatus.SHORTLIST
    )
    return workspace.id, program.id


def test_export_endpoints_and_settings_patch(tmp_path: Path) -> None:
    client, repo, _sent, _settings = _client(tmp_path)
    with client:
        workspace_id, program_id = _seed_program(repo)

        state = client.get(f"/api/workspaces/{workspace_id}").json()
        assert state["email_verified"] is False
        assert state["digest_freq"] == "weekly"
        assert state["email_configured"] is True

        patched = client.patch(
            f"/api/workspaces/{workspace_id}", json={"digest_freq": "bidaily"}
        )
        assert patched.status_code == 200
        assert patched.json()["digest_freq"] == "bidaily"
        assert client.patch(
            f"/api/workspaces/{workspace_id}", json={"digest_freq": "hourly"}
        ).status_code == 422
        assert client.patch(
            f"/api/workspaces/{workspace_id}", json={"owner_email": "x@y.z"}
        ).status_code == 422

        xlsx = client.get(f"/api/workspaces/{workspace_id}/export.xlsx")
        assert xlsx.status_code == 200
        assert "spreadsheetml" in xlsx.headers["content-type"]
        assert "attachment" in xlsx.headers["content-disposition"]
        import io

        from openpyxl import load_workbook

        workbook = load_workbook(io.BytesIO(xlsx.content))
        assert workbook.sheetnames == [
            "Programs",
            "Deadlines & Risk",
            "Essay & Docs Checklist",
            "Change Log",
        ]

        csv_response = client.get(f"/api/workspaces/{workspace_id}/export.csv")
        assert csv_response.status_code == 200
        assert csv_response.headers["content-type"].startswith("text/csv")
        assert "Example University" in csv_response.text

        ics = client.get(f"/api/workspaces/{workspace_id}/export.ics")
        assert ics.status_code == 200
        assert ics.headers["content-type"].startswith("text/calendar")
        assert "BEGIN:VCALENDAR" in ics.text
        assert "BEGIN:VALARM" in ics.text

        single = client.get(
            f"/api/workspaces/{workspace_id}/export.ics",
            params={"program_id": program_id},
        )
        assert single.status_code == 200
        assert program_id in single.text
        missing = client.get(
            f"/api/workspaces/{workspace_id}/export.ics",
            params={"program_id": "not-a-real-program"},
        )
        assert missing.status_code == 404

        sheets = client.post(f"/api/workspaces/{workspace_id}/export/google-sheets")
        assert sheets.status_code == 503
        assert "not configured" in sheets.json()["detail"]

        assert client.get("/api/workspaces/nope/export.xlsx").status_code == 404


def test_preview_verification_and_test_digest_flow(tmp_path: Path) -> None:
    client, repo, sent, _settings = _client(tmp_path)
    with client:
        workspace_id, _program_id = _seed_program(repo)
        preview = client.get(f"/api/workspaces/{workspace_id}/digest/preview")
        assert preview.status_code == 200
        body = preview.json()
        assert "deadline(s) in the next 30 days" in body["subject"]
        assert "Omowe Digest" in body["html"]
        assert body["email_verified"] is False
        assert body["email_configured"] is True
        assert body["counts"]["programs_included"] == 1

        blocked = client.post(f"/api/workspaces/{workspace_id}/digest/test")
        assert blocked.status_code == 409
        assert sent == []

        requested = client.post(f"/api/workspaces/{workspace_id}/email/verify/request")
        assert requested.status_code == 200
        assert requested.json()["sent"] is True
        assert requested.json()["to"] == "owner@example.com"
        assert len(sent) == 1
        to_email, subject, html_body = sent[0]
        assert to_email == "owner@example.com"
        assert subject == "Verify your Omowe email"
        token = repo.get_workspace(workspace_id).email_verification_token
        assert token and token in html_body

        wrong = client.post(
            f"/api/workspaces/{workspace_id}/email/verify/confirm",
            json={"token": "wrong-token"},
        )
        assert wrong.status_code == 400
        assert client.post(
            f"/api/workspaces/{workspace_id}/email/verify/confirm", json={"token": ""}
        ).status_code == 422

        confirmed = client.post(
            f"/api/workspaces/{workspace_id}/email/verify/confirm", json={"token": token}
        )
        assert confirmed.status_code == 200
        assert confirmed.json()["email_verified"] is True
        assert repo.get_workspace(workspace_id).email_verification_expires_at is None

        test_send = client.post(f"/api/workspaces/{workspace_id}/digest/test")
        assert test_send.status_code == 200
        assert test_send.json()["sent"] is True
        assert test_send.json()["to"] == "owner@example.com"
        assert len(sent) == 2
        assert "Omowe Digest" in sent[1][2]
        assert repo.get_workspace(workspace_id).last_digest_sent_at is None  # test send only


def test_unconfigured_smtp_blocks_verification_and_test_send(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'digest.db'}"
    settings = _smtp_settings(database_url=db_url, email_from="", smtp_user="", smtp_password="")
    client, repo, sent, _settings = _client(tmp_path, settings)
    with client:
        workspace_id, _program_id = _seed_program(repo)
        preview = client.get(f"/api/workspaces/{workspace_id}/digest/preview")
        assert preview.json()["email_configured"] is False
        response = client.post(f"/api/workspaces/{workspace_id}/email/verify/request")
        assert response.status_code == 503
        assert "Gmail SMTP is not configured" in response.json()["detail"]
        assert sent == []

        repo.set_email_verification(
            workspace_id, "tok-test", datetime.now(UTC) + timedelta(minutes=10)
        )
        assert repo.verify_email(workspace_id, "tok-test") is True
        blocked = client.post(f"/api/workspaces/{workspace_id}/digest/test")
        assert blocked.status_code == 503
        assert sent == []


def test_expired_verification_token_is_rejected(tmp_path: Path) -> None:
    repo = Repository(make_engine(f"sqlite:///{tmp_path / 'expire.db'}"))
    repo.init_db()
    workspace = repo.get_or_create_workspace("owner@example.com")
    past = datetime.now(UTC) - timedelta(minutes=1)
    repo.set_email_verification(workspace.id, "expired-token", past)
    assert repo.verify_email(workspace.id, "expired-token") is False
    assert repo.get_workspace(workspace.id).email_verified is False


def test_scheduled_digest_respects_frequency_and_verification(tmp_path: Path) -> None:
    repo = Repository(make_engine(f"sqlite:///{tmp_path / 'sched.db'}"))
    repo.init_db()
    settings = _smtp_settings(database_url=f"sqlite:///{tmp_path / 'sched.db'}")

    unverified = repo.get_or_create_workspace("unverified@example.com")
    _seed_program(repo, "unverified@example.com")

    verified = repo.get_or_create_workspace("verified@example.com")
    repo.set_email_verification(verified.id, "code", datetime.now(UTC) + timedelta(minutes=10))
    assert repo.verify_email(verified.id, "code") is True
    _seed_program(repo, "verified@example.com")

    sent: list[tuple[str, str, str]] = []
    sender = lambda to_email, subject, html_body: sent.append((to_email, subject, html_body))  # noqa: E731

    dry = run_scheduled(repo, now=NOW, dry_run=True, settings=settings, sender=sender)
    statuses = {entry["workspace_id"]: entry["status"] for entry in dry}
    assert statuses[unverified.id] == "skipped_unverified"
    assert statuses[verified.id] == "would_send"
    assert sent == []

    first = run_scheduled(repo, now=NOW, settings=settings, sender=sender)
    statuses = {entry["workspace_id"]: entry["status"] for entry in first}
    assert statuses[unverified.id] == "skipped_unverified"
    assert statuses[verified.id] == "sent"
    assert len(sent) == 1
    assert sent[0][0] == "verified@example.com"
    assert "Omowe Digest" in sent[0][2]
    assert repo.get_workspace(verified.id).last_digest_sent_at is not None

    # Weekly is now not due a day later.
    not_due = run_scheduled(
        repo, now=NOW + timedelta(days=1), settings=settings, sender=sender
    )
    statuses = {entry["workspace_id"]: entry["status"] for entry in not_due}
    assert statuses[verified.id] == "not_due"
    assert len(sent) == 1

    # Daily preference sends the next day.
    repo.update_workspace_settings(verified.id, digest_freq="daily")
    due_daily = run_scheduled(
        repo, now=NOW + timedelta(days=1), settings=settings, sender=sender
    )
    statuses = {entry["workspace_id"]: entry["status"] for entry in due_daily}
    assert statuses[verified.id] == "sent"
    assert len(sent) == 2
