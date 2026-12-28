"""FastAPI backend for Omowe: REST endpoints and SSE live execution trace."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

from agent.llm import LLMError
from agent.pipeline import TERMINAL_STATUSES, Pipeline
from agent.profiler import ProfileParseError, ProfilerAgent, compute_missing_fields
from app.config import Settings, get_settings
from app.schemas import (
    DATE_OVERRIDE_FIELDS,
    MANUAL_OVERRIDE_FIELDS,
    ApplicantProfile,
    ChatMessage,
    EmailVerifyConfirmRequest,
    FundingType,
    JobCreateRequest,
    ProfilerTurnRequest,
    RescoreRequest,
    WorkspaceCreateRequest,
    WorkspaceProgramPatch,
    WorkspaceSettingsPatch,
)
from db.models import ScrapeJobRow
from db.repository import Repository, make_engine
from exports import calendar_ics, digest, spreadsheet
from ml.ranker import RankerError
from ml.service import MLService, MLServiceError

logger = logging.getLogger("omowe.api")

SSE_POLL_SECONDS = 0.3
SSE_HEARTBEAT_SECONDS = 15.0
SSE_HEADERS = {
    "Cache-Control": "no-cache",
    "X-Accel-Buffering": "no",
    "Connection": "keep-alive",
}


def _sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, default=str)}\n\n"


def _job_dict(job: ScrapeJobRow) -> dict[str, Any]:
    return {
        "id": job.id,
        "workspace_id": job.workspace_id,
        "mode": job.mode,
        "target_count": job.target_count,
        "completed_count": job.completed_count,
        "status": job.status,
        "trace_log": list(job.trace_log_json or []),
        "created_at": job.created_at,
        "updated_at": job.updated_at,
    }


def _workspace_settings(workspace: Any, settings: Settings) -> dict[str, Any]:
    return {
        "workspace_id": workspace.id,
        "owner_email": workspace.owner_email,
        "email_verified": bool(workspace.email_verified),
        "digest_freq": workspace.digest_freq,
        "last_digest_sent_at": workspace.last_digest_sent_at,
        "email_configured": settings.email_configured(),
        "google_sheets_configured": settings.google_sheets_configured(),
    }


async def _run_job_task(pipeline: Pipeline, job_id: str) -> None:
    try:
        await pipeline.run_job(job_id)
    except asyncio.CancelledError:
        raise
    except Exception:  # pipeline records failures in the job; log anything else
        logger.exception("Job %s crashed", job_id)


def _normalize_overrides(manual_overrides: dict[str, Any]) -> dict[str, Any]:
    """Validate override keys and values. ``None`` clears one override."""
    unknown = set(manual_overrides) - MANUAL_OVERRIDE_FIELDS
    if unknown:
        raise HTTPException(
            status_code=422,
            detail=f"Fields cannot be overridden: {', '.join(sorted(unknown))}",
        )
    normalized: dict[str, Any] = {}
    for key, value in manual_overrides.items():
        if value is None or (isinstance(value, str) and not value.strip()):
            normalized[key] = None
            continue
        if key in DATE_OVERRIDE_FIELDS:
            try:
                parsed = date.fromisoformat(str(value).strip())
            except ValueError as exc:
                raise HTTPException(
                    status_code=422,
                    detail=f"{key} must be an ISO date (YYYY-MM-DD)",
                ) from exc
            normalized[key] = parsed.isoformat()
        elif key == "funding_type":
            try:
                normalized[key] = FundingType(str(value).strip().lower()).value
            except ValueError as exc:
                raise HTTPException(
                    status_code=422, detail="Invalid funding_type value"
                ) from exc
        else:
            if not isinstance(value, str):
                raise HTTPException(status_code=422, detail=f"{key} must be a string")
            normalized[key] = value.strip()
    return normalized


def create_app(
    *,
    repo: Repository | None = None,
    profiler: ProfilerAgent | None = None,
    pipeline: Pipeline | None = None,
    settings: Settings | None = None,
    ml_service: MLService | None = None,
    send_email: Callable[[str, str, str], None] | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    repo = repo or Repository(make_engine(settings.database_url))
    repo.init_db()
    profiler = profiler or ProfilerAgent()
    ml_service = ml_service or MLService(repo, settings=settings)
    pipeline = pipeline or Pipeline(repo, settings=settings, ml_service=ml_service)
    mailer: Callable[[str, str, str], None] = send_email or digest.send_html_email
    tasks: set[asyncio.Task[Any]] = set()

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        yield
        for task in list(tasks):
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    app = FastAPI(title=settings.app_name, version="0.3.0", lifespan=lifespan)
    app.state.repo = repo
    app.state.profiler = profiler
    app.state.pipeline = pipeline
    app.state.ml_service = ml_service
    app.state.settings = settings
    app.state.tasks = tasks

    def workspace_or_404(workspace_id: str) -> Any:
        workspace = repo.get_workspace(workspace_id)
        if workspace is None:
            raise HTTPException(status_code=404, detail="Workspace not found")
        return workspace

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "config": settings.status_summary()}

    # ── Workspaces ───────────────────────────────────────────────────

    @app.post("/api/workspaces")
    def create_workspace(payload: WorkspaceCreateRequest) -> dict[str, Any]:
        workspace = repo.get_or_create_workspace(payload.owner_email)
        return {"workspace_id": workspace.id, "owner_email": workspace.owner_email}

    @app.get("/api/workspaces/{workspace_id}")
    def get_workspace(workspace_id: str) -> dict[str, Any]:
        workspace = workspace_or_404(workspace_id)
        row = repo.get_latest_profile(workspace_id)
        profile = ApplicantProfile.model_validate(row.structured_json or {}) if row else None
        history = list(row.raw_chat_history or []) if row else []
        return {
            **_workspace_settings(workspace, settings),
            "profile": profile.model_dump(mode="json") if profile else None,
            "history": history,
            "missing_fields": compute_missing_fields(profile) if profile else None,
        }

    # ── Profiler chat ────────────────────────────────────────────────

    @app.post("/api/workspaces/{workspace_id}/profiler/turn")
    async def profiler_turn(
        workspace_id: str, payload: ProfilerTurnRequest
    ) -> dict[str, Any]:
        workspace = workspace_or_404(workspace_id)
        row = repo.get_latest_profile(workspace_id)
        current = ApplicantProfile.model_validate(row.structured_json or {}) if row else None
        try:
            history = (
                [ChatMessage.model_validate(item) for item in (row.raw_chat_history or [])]
                if row
                else []
            )
        except ValueError:
            history = []
        try:
            turn = await profiler.next_turn(history, payload.message, current)
        except LLMError as exc:
            raise HTTPException(status_code=502, detail=f"LLM error: {exc}") from exc
        except ProfileParseError as exc:
            raise HTTPException(
                status_code=502, detail=f"Profiler reply failed validation: {exc}"
            ) from exc

        new_history = [
            *history,
            ChatMessage(role="user", content=payload.message),
            ChatMessage(role="assistant", content=turn.reply),
        ]
        repo.upsert_profile(
            workspace.id,
            turn.profile,
            raw_chat_history=[message.model_dump() for message in new_history],
        )
        return {
            "reply": turn.reply,
            "profile": turn.profile.model_dump(mode="json"),
            "missing_fields": turn.missing_fields,
            "ready": turn.ready,
            "history": [message.model_dump() for message in new_history],
        }

    # ── Jobs ─────────────────────────────────────────────────────────

    @app.post("/api/jobs", status_code=202)
    async def create_job(payload: JobCreateRequest) -> dict[str, Any]:
        workspace_or_404(payload.workspace_id)
        row = repo.get_latest_profile(payload.workspace_id)
        if row is None:
            raise HTTPException(
                status_code=409, detail="No applicant profile. Finish the profiler chat first."
            )
        try:
            profile = ApplicantProfile.model_validate(row.structured_json or {})
            job = pipeline.create_job(
                payload.workspace_id, profile, payload.mode, payload.target_count
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        task = asyncio.create_task(_run_job_task(pipeline, job.id))
        tasks.add(task)
        task.add_done_callback(tasks.discard)
        fresh = repo.get_scrape_job(job.id) or job
        return _job_dict(fresh)

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> dict[str, Any]:
        job = repo.get_scrape_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return _job_dict(job)

    @app.get("/api/workspaces/{workspace_id}/jobs")
    def list_jobs(workspace_id: str, limit: int = 10) -> list[dict[str, Any]]:
        workspace_or_404(workspace_id)
        limit = max(1, min(limit, 50))
        return [_job_dict(job) for job in repo.list_scrape_jobs(workspace_id, limit=limit)]

    @app.get("/api/jobs/{job_id}/trace")
    async def stream_job_trace(job_id: str, request: Request) -> StreamingResponse:
        if repo.get_scrape_job(job_id) is None:
            raise HTTPException(status_code=404, detail="Job not found")

        async def event_stream() -> AsyncIterator[str]:
            sent = 0
            last_heartbeat = time.monotonic()
            while True:
                if await request.is_disconnected():
                    break
                job = repo.get_scrape_job(job_id)
                if job is None:
                    yield _sse("error", {"detail": "Job not found"})
                    break
                trace = job.trace_log_json or []
                while sent < len(trace):
                    event = trace[sent]
                    sent += 1
                    yield _sse("trace", event)
                if job.status in TERMINAL_STATUSES:
                    yield _sse(
                        "done",
                        {
                            "job_id": job.id,
                            "status": job.status,
                            "completed_count": job.completed_count,
                            "target_count": job.target_count,
                        },
                    )
                    break
                now = time.monotonic()
                if now - last_heartbeat >= SSE_HEARTBEAT_SECONDS:
                    yield ": keepalive\n\n"
                    last_heartbeat = now
                await asyncio.sleep(SSE_POLL_SECONDS)

        return StreamingResponse(
            event_stream(), media_type="text/event-stream", headers=SSE_HEADERS
        )

    # ── Workspace programs (editable live sheet) ─────────────────────

    @app.get("/api/workspaces/{workspace_id}/programs")
    def list_programs(workspace_id: str) -> list[dict[str, Any]]:
        workspace_or_404(workspace_id)
        return repo.list_workspace_programs(workspace_id)

    @app.patch("/api/workspaces/{workspace_id}/programs/{program_id}")
    def patch_program(
        workspace_id: str, program_id: str, payload: WorkspaceProgramPatch
    ) -> dict[str, Any]:
        workspace_or_404(workspace_id)
        if repo.get_effective_program(workspace_id, program_id) is None:
            raise HTTPException(
                status_code=404, detail="Program is not part of this workspace"
            )
        overrides = (
            _normalize_overrides(payload.manual_overrides)
            if payload.manual_overrides is not None
            else None
        )
        if payload.user_status is None and overrides is None:
            raise HTTPException(status_code=422, detail="No changes supplied")
        repo.update_workspace_program(
            workspace_id,
            program_id,
            user_status=payload.user_status,
            manual_overrides=overrides,
        )
        if payload.user_status is not None:
            # Feedback re-ranking: Shortlist / Maybe / Skip labels change ranks.
            try:
                ml_service.rescore_workspace(workspace_id)
            except (MLServiceError, RankerError, ValueError) as exc:
                logger.warning("Re-rank after status change failed: %s", exc)
        effective = repo.get_effective_program(workspace_id, program_id)
        if effective is None:
            raise HTTPException(status_code=404, detail="Program is not part of this workspace")
        return effective

    # ── ML scoring, risk and evaluation ──────────────────────────────

    @app.post("/api/workspaces/{workspace_id}/rescore")
    def rescore_workspace(
        workspace_id: str, payload: RescoreRequest | None = None
    ) -> dict[str, Any]:
        workspace_or_404(workspace_id)
        weights = payload.weights.model_dump() if payload and payload.weights else None
        alpha = payload.feedback_alpha if payload else None
        try:
            return ml_service.rescore_workspace(
                workspace_id, weights=weights, feedback_alpha=alpha
            )
        except MLServiceError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        except RankerError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc

    @app.get("/api/workspaces/{workspace_id}/ml/summary")
    def ml_summary(workspace_id: str) -> dict[str, Any]:
        workspace_or_404(workspace_id)
        return ml_service.summary(workspace_id)

    @app.get("/api/workspaces/{workspace_id}/ml/evaluation")
    def ml_evaluation(workspace_id: str) -> dict[str, Any]:
        workspace_or_404(workspace_id)
        return ml_service.evaluation()

    @app.post("/api/workspaces/{workspace_id}/ml/confidence")
    def ml_confidence(workspace_id: str) -> dict[str, Any]:
        workspace_or_404(workspace_id)
        return ml_service.rescore_confidence(workspace_id)

    # ── Exports: .xlsx / .csv / .ics and optional Google Sheets ─────

    @app.get("/api/workspaces/{workspace_id}/export.xlsx")
    def export_xlsx(workspace_id: str) -> Response:
        workspace_or_404(workspace_id)
        content = spreadsheet.export_workspace_xlsx(repo, workspace_id)
        filename = f"omowe-{workspace_id[:8]}-programs.xlsx"
        return Response(
            content=content,
            media_type=(
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
            ),
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/workspaces/{workspace_id}/export.csv")
    def export_csv(workspace_id: str) -> Response:
        workspace_or_404(workspace_id)
        content = spreadsheet.export_workspace_csv(repo, workspace_id)
        filename = f"omowe-{workspace_id[:8]}-programs.csv"
        return Response(
            content=content.encode("utf-8"),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.get("/api/workspaces/{workspace_id}/export.ics")
    def export_ics(workspace_id: str, program_id: str | None = None) -> Response:
        workspace_or_404(workspace_id)
        if program_id is not None and repo.get_effective_program(workspace_id, program_id) is None:
            raise HTTPException(
                status_code=404, detail="Program is not part of this workspace"
            )
        content = calendar_ics.export_workspace_ics(
            repo, workspace_id, program_id=program_id
        )
        filename = (
            f"omowe-{workspace_id[:8]}-{program_id[:8]}.ics"
            if program_id
            else f"omowe-{workspace_id[:8]}-shortlist.ics"
        )
        return Response(
            content=content.encode("utf-8"),
            media_type="text/calendar; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/api/workspaces/{workspace_id}/export/google-sheets")
    def sync_google_sheets(workspace_id: str) -> dict[str, Any]:
        workspace_or_404(workspace_id)
        if not settings.google_sheets_configured():
            raise HTTPException(
                status_code=503,
                detail=(
                    "Google Sheets sync is not configured. Set "
                    "GOOGLE_SERVICE_ACCOUNT_FILE and GOOGLE_SHEETS_ID, or use the "
                    ".xlsx download instead."
                ),
            )
        try:
            return spreadsheet.sync_workspace_to_google_sheets(
                repo, workspace_id, settings=settings
            )
        except spreadsheet.SpreadsheetError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    # ── Workspace settings, digest preview and email verification ────

    @app.patch("/api/workspaces/{workspace_id}")
    def patch_workspace(
        workspace_id: str, payload: WorkspaceSettingsPatch
    ) -> dict[str, Any]:
        workspace_or_404(workspace_id)
        workspace = repo.update_workspace_settings(
            workspace_id, digest_freq=payload.digest_freq.value
        )
        return _workspace_settings(workspace, settings)

    @app.get("/api/workspaces/{workspace_id}/digest/preview")
    def digest_preview(workspace_id: str) -> dict[str, Any]:
        workspace = workspace_or_404(workspace_id)
        content = digest.build_workspace_digest(repo, workspace)
        return {
            "workspace_id": workspace_id,
            "subject": content.subject,
            "html": content.html,
            "counts": content.counts,
            "digest_freq": content.digest_freq,
            "due": content.due,
            "generated_at": content.generated_at,
            "email_verified": bool(workspace.email_verified),
            "email_configured": settings.email_configured(),
        }

    @app.post("/api/workspaces/{workspace_id}/email/verify/request")
    def request_email_verification(workspace_id: str) -> dict[str, Any]:
        workspace = workspace_or_404(workspace_id)
        if not settings.email_configured():
            raise HTTPException(
                status_code=503,
                detail=(
                    "Gmail SMTP is not configured. Set EMAIL_FROM, SMTP_USER and "
                    "SMTP_PASSWORD."
                ),
            )
        token = digest.generate_verification_token()
        expires_at = datetime.now(UTC) + timedelta(
            minutes=settings.email_verification_minutes
        )
        repo.set_email_verification(workspace.id, token, expires_at)
        try:
            digest.send_verification_email(
                workspace.owner_email,
                token,
                settings=settings,
                expires_minutes=settings.email_verification_minutes,
                sender=mailer,
            )
        except digest.DigestError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            "sent": True,
            "to": workspace.owner_email,
            "expires_at": expires_at.isoformat(),
            "expires_minutes": settings.email_verification_minutes,
        }

    @app.post("/api/workspaces/{workspace_id}/email/verify/confirm")
    def confirm_email_verification(
        workspace_id: str, payload: EmailVerifyConfirmRequest
    ) -> dict[str, Any]:
        workspace_or_404(workspace_id)
        if not repo.verify_email(workspace_id, payload.token):
            raise HTTPException(
                status_code=400, detail="Invalid or expired verification code"
            )
        workspace = workspace_or_404(workspace_id)
        return _workspace_settings(workspace, settings)

    @app.post("/api/workspaces/{workspace_id}/digest/test")
    def send_test_digest(workspace_id: str) -> dict[str, Any]:
        workspace = workspace_or_404(workspace_id)
        if not workspace.email_verified:
            raise HTTPException(
                status_code=409,
                detail="Verify your email before sending digests.",
            )
        if not settings.email_configured():
            raise HTTPException(
                status_code=503,
                detail=(
                    "Gmail SMTP is not configured. Set EMAIL_FROM, SMTP_USER and "
                    "SMTP_PASSWORD."
                ),
            )
        try:
            content = digest.send_test_digest(repo, workspace, sender=mailer)
        except digest.DigestError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        return {
            "sent": True,
            "to": workspace.owner_email,
            "subject": content.subject,
            "counts": content.counts,
        }

    return app


app = create_app()
