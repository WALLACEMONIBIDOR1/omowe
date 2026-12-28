"""CRUD repository with workspace isolation and manual-override locking."""

from __future__ import annotations

import hmac
import json
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import Engine, create_engine, inspect, select
from sqlalchemy.orm import sessionmaker

from app.schemas import (
    ApplicantProfile,
    ChangeEvent,
    ProgramRecord,
    ScrapeJobStatus,
    ScrapeMode,
    UserStatus,
)
from db.models import (
    ApplicantProfileRow,
    Base,
    ChangeEventRow,
    Program,
    ScrapeJobRow,
    Workspace,
    WorkspaceProgram,
)


def make_engine(database_url: str) -> Engine:
    """Create a SQLAlchemy engine for SQLite or PostgreSQL URLs."""
    connect_args: dict[str, Any] = {}
    if database_url.startswith("sqlite"):
        connect_args["check_same_thread"] = False
    return create_engine(database_url, future=True, connect_args=connect_args)


# Fields tracked for change detection when a program is re-scraped.
TRACKED_FIELDS = (
    "institution",
    "program_name",
    "degree",
    "country",
    "funding_type",
    "admission_deadline",
    "funding_deadline",
    "priority_deadline",
    "cycle_status",
    "docs_and_essays_json",
    "evidence_snippet",
)


def _serialize(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (list, dict)):
        return json.dumps(value, sort_keys=True, ensure_ascii=False)
    return str(value)


def _aware(value: datetime | None) -> datetime | None:
    """Treat naive datetimes (for example from SQLite) as UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class Repository:
    """Single entry point for database reads and writes.

    Workspace isolation: user state lives only in ``workspace_programs``.
    Manual override locking: re-scrape updates ``programs`` and writes
    ``change_events``, but never writes ``manual_overrides_json``.
    """

    def __init__(self, engine: Engine) -> None:
        self.engine = engine
        self._session_factory = sessionmaker(bind=engine, expire_on_commit=False, future=True)

    def init_db(self) -> None:
        Base.metadata.create_all(self.engine)
        self._ensure_workspace_columns()

    def _ensure_workspace_columns(self) -> None:
        """Add Slice 4 workspace columns to databases created before them."""
        inspector = inspect(self.engine)
        if "workspaces" not in inspector.get_table_names():
            return
        existing = {column["name"] for column in inspector.get_columns("workspaces")}
        statements: list[str] = []
        if "email_verification_token" not in existing:
            statements.append(
                "ALTER TABLE workspaces ADD COLUMN email_verification_token VARCHAR(128)"
            )
        if "email_verification_expires_at" not in existing:
            expires_type = (
                "TIMESTAMP WITH TIME ZONE"
                if self.engine.dialect.name == "postgresql"
                else "DATETIME"
            )
            statements.append(
                f"ALTER TABLE workspaces ADD COLUMN email_verification_expires_at {expires_type}"
            )
        if statements:
            with self.engine.begin() as connection:
                for statement in statements:
                    connection.exec_driver_sql(statement)

    # ── Workspaces & profiles ────────────────────────────────────────

    def get_or_create_workspace(
        self, owner_email: str, digest_freq: str = "weekly"
    ) -> Workspace:
        email = owner_email.strip().lower()
        with self._session_factory.begin() as session:
            workspace = session.scalar(select(Workspace).where(Workspace.owner_email == email))
            if workspace is None:
                workspace = Workspace(owner_email=email, digest_freq=digest_freq)
                session.add(workspace)
                session.flush()
            return workspace

    def get_workspace(self, workspace_id: str) -> Workspace | None:
        with self._session_factory() as session:
            return session.get(Workspace, workspace_id)

    def list_workspaces(self) -> list[Workspace]:
        with self._session_factory() as session:
            return list(session.scalars(select(Workspace).order_by(Workspace.created_at)))

    def update_workspace_settings(
        self, workspace_id: str, *, digest_freq: str | None = None
    ) -> Workspace:
        with self._session_factory.begin() as session:
            workspace = session.get(Workspace, workspace_id)
            if workspace is None:
                raise LookupError(f"Workspace {workspace_id} not found")
            if digest_freq is not None:
                workspace.digest_freq = digest_freq
            session.flush()
            session.refresh(workspace)
            return workspace

    def set_email_verification(
        self, workspace_id: str, token: str, expires_at: datetime
    ) -> Workspace:
        with self._session_factory.begin() as session:
            workspace = session.get(Workspace, workspace_id)
            if workspace is None:
                raise LookupError(f"Workspace {workspace_id} not found")
            workspace.email_verification_token = token
            workspace.email_verification_expires_at = expires_at
            session.flush()
            session.refresh(workspace)
            return workspace

    def verify_email(
        self, workspace_id: str, token: str, *, now: datetime | None = None
    ) -> bool:
        """Mark the owner email verified when the token matches and has not expired."""
        now = _aware(now or datetime.now(UTC))
        with self._session_factory.begin() as session:
            workspace = session.get(Workspace, workspace_id)
            if workspace is None or not workspace.email_verification_token:
                return False
            expires_at = _aware(workspace.email_verification_expires_at)
            if expires_at is None or expires_at <= now:
                return False
            if not hmac.compare_digest(workspace.email_verification_token, token.strip()):
                return False
            workspace.email_verified = True
            workspace.email_verification_token = None
            workspace.email_verification_expires_at = None
            session.flush()
            return True

    def mark_digest_sent(self, workspace_id: str, sent_at: datetime) -> Workspace:
        with self._session_factory.begin() as session:
            workspace = session.get(Workspace, workspace_id)
            if workspace is None:
                raise LookupError(f"Workspace {workspace_id} not found")
            workspace.last_digest_sent_at = sent_at
            session.flush()
            session.refresh(workspace)
            return workspace

    def upsert_profile(
        self,
        workspace_id: str,
        profile: ApplicantProfile,
        raw_chat_history: list[dict[str, Any]] | None = None,
    ) -> ApplicantProfileRow:
        with self._session_factory.begin() as session:
            row = session.scalar(
                select(ApplicantProfileRow)
                .where(ApplicantProfileRow.workspace_id == workspace_id)
                .order_by(ApplicantProfileRow.created_at.desc())
            )
            payload = profile.model_dump(mode="json")
            if row is None:
                row = ApplicantProfileRow(
                    workspace_id=workspace_id,
                    raw_chat_history=raw_chat_history or [],
                    structured_json=payload,
                )
                session.add(row)
            else:
                row.structured_json = payload
                if raw_chat_history is not None:
                    row.raw_chat_history = raw_chat_history
            session.flush()
            return row

    # ── Programs ─────────────────────────────────────────────────────

    def upsert_program(
        self,
        record: ProgramRecord,
        *,
        workspace_id: str | None = None,
        user_status: UserStatus | None = None,
    ) -> tuple[Program, list[ChangeEvent]]:
        """Insert or update a program keyed by canonical_url.

        Returns the program row and the change events emitted by this write.
        Never touches existing ``manual_overrides_json`` or ``user_status``.
        """
        with self._session_factory.begin() as session:
            program = session.scalar(
                select(Program).where(Program.canonical_url == record.canonical_url)
            )
            events: list[ChangeEventRow] = []
            payload = {
                "source_url": record.source_url,
                "institution": record.institution,
                "program_name": record.program_name,
                "degree": record.degree,
                "country": record.country,
                "funding_type": record.funding_type.value,
                "admission_deadline": record.admission_deadline,
                "funding_deadline": record.funding_deadline,
                "priority_deadline": record.priority_deadline,
                "cycle_status": record.cycle_status.value,
                "docs_and_essays_json": [
                    item.model_dump(mode="json") for item in record.docs_and_essays
                ],
                "evidence_snippet": record.evidence_snippet,
                "confidence_label": record.confidence_label.value,
                "confidence_score": record.confidence_score,
                "scraped_at": record.scraped_at,
                "snapshot_hash": record.snapshot_hash,
            }
            if program is None:
                program = Program(canonical_url=record.canonical_url, **payload)
                session.add(program)
                session.flush()
            else:
                for field in TRACKED_FIELDS:
                    old = _serialize(getattr(program, field))
                    new = _serialize(payload[field])
                    if old != new:
                        events.append(
                            ChangeEventRow(
                                program_id=program.id,
                                field_changed=field,
                                old_value=old,
                                new_value=new,
                            )
                        )
                for key, value in payload.items():
                    setattr(program, key, value)
                session.flush()
                session.add_all(events)
                session.flush()

            if workspace_id is not None:
                link = session.scalar(
                    select(WorkspaceProgram).where(
                        WorkspaceProgram.workspace_id == workspace_id,
                        WorkspaceProgram.program_id == program.id,
                    )
                )
                if link is None:
                    link = WorkspaceProgram(
                        workspace_id=workspace_id,
                        program_id=program.id,
                        user_status=(user_status or UserStatus.MAYBE).value,
                        manual_overrides_json={},
                    )
                    session.add(link)
                    session.flush()

            session.refresh(program)
            return program, [
                ChangeEvent(
                    program_id=e.program_id,
                    field_changed=e.field_changed,
                    old_value=e.old_value,
                    new_value=e.new_value,
                    detected_at=e.detected_at,
                )
                for e in events
            ]

    def list_all_programs(self) -> list[Program]:
        with self._session_factory() as session:
            return list(session.scalars(select(Program).order_by(Program.institution)))

    def list_tracked_programs(
        self, workspace_id: str | None = None, limit: int | None = None
    ) -> list[Program]:
        """Program rows to re-check; optionally only those linked to one workspace."""
        with self._session_factory() as session:
            statement = select(Program).order_by(Program.institution, Program.program_name)
            if workspace_id is not None:
                statement = statement.join(
                    WorkspaceProgram, WorkspaceProgram.program_id == Program.id
                ).where(WorkspaceProgram.workspace_id == workspace_id)
            if limit is not None:
                statement = statement.limit(limit)
            return list(session.scalars(statement))

    def get_program_by_url(self, canonical_url: str) -> Program | None:
        with self._session_factory() as session:
            return session.scalar(select(Program).where(Program.canonical_url == canonical_url))

    # ── Workspace programs (user state) ──────────────────────────────

    def link_program_to_workspace(
        self,
        workspace_id: str,
        program_id: str,
        *,
        user_status: UserStatus | None = None,
    ) -> WorkspaceProgram:
        with self._session_factory.begin() as session:
            link = session.scalar(
                select(WorkspaceProgram).where(
                    WorkspaceProgram.workspace_id == workspace_id,
                    WorkspaceProgram.program_id == program_id,
                )
            )
            if link is None:
                link = WorkspaceProgram(
                    workspace_id=workspace_id,
                    program_id=program_id,
                    user_status=(user_status or UserStatus.MAYBE).value,
                    manual_overrides_json={},
                )
                session.add(link)
                session.flush()
            return link

    def update_workspace_program(
        self,
        workspace_id: str,
        program_id: str,
        *,
        user_status: UserStatus | None = None,
        manual_overrides: dict[str, Any] | None = None,
        replace_overrides: bool = False,
        fit_score: float | None = None,
        score_breakdown: dict[str, Any] | None = None,
        risk_tier: str | None = None,
        recommended_start_date: date | None = None,
        rank_position: int | None = None,
    ) -> WorkspaceProgram:
        """Update user-owned state for one workspace only.

        Manual overrides merge by key by default. Pass ``replace_overrides=True``
        to replace the whole override dict.
        """
        with self._session_factory.begin() as session:
            link = session.scalar(
                select(WorkspaceProgram).where(
                    WorkspaceProgram.workspace_id == workspace_id,
                    WorkspaceProgram.program_id == program_id,
                )
            )
            if link is None:
                raise LookupError(
                    f"Program {program_id} is not linked to workspace {workspace_id}"
                )
            if user_status is not None:
                link.user_status = user_status.value
            if manual_overrides is not None:
                if replace_overrides:
                    link.manual_overrides_json = {
                        key: value for key, value in manual_overrides.items() if value is not None
                    }
                else:
                    merged = dict(link.manual_overrides_json or {})
                    for key, value in manual_overrides.items():
                        if value is None:
                            merged.pop(key, None)
                        else:
                            merged[key] = value
                    link.manual_overrides_json = merged
            if fit_score is not None:
                link.fit_score = fit_score
            if score_breakdown is not None:
                link.score_breakdown_json = score_breakdown
            if risk_tier is not None:
                link.risk_tier = risk_tier
            if recommended_start_date is not None:
                link.recommended_start_date = recommended_start_date
            if rank_position is not None:
                link.rank_position = rank_position
            session.flush()
            session.refresh(link)
            return link

    def update_workspace_program_ml(
        self,
        workspace_id: str,
        program_id: str,
        *,
        fit_score: float | None,
        score_breakdown: dict[str, Any],
        risk_tier: str | None,
        recommended_start_date: date | None,
        rank_position: int | None,
    ) -> WorkspaceProgram:
        """Write ML-owned fields only. Overrides, status and deadlines are untouched.

        Unlike ``update_workspace_program``, ``None`` clears ML fields (for example
        a recommended start date when no upcoming deadline exists).
        """
        with self._session_factory.begin() as session:
            link = session.scalar(
                select(WorkspaceProgram).where(
                    WorkspaceProgram.workspace_id == workspace_id,
                    WorkspaceProgram.program_id == program_id,
                )
            )
            if link is None:
                raise LookupError(
                    f"Program {program_id} is not linked to workspace {workspace_id}"
                )
            link.fit_score = fit_score
            link.score_breakdown_json = score_breakdown
            link.risk_tier = risk_tier
            link.recommended_start_date = recommended_start_date
            link.rank_position = rank_position
            session.flush()
            session.refresh(link)
            return link

    def update_program_confidence(
        self, program_id: str, *, label: str, score: float
    ) -> Program | None:
        """Update only the ML confidence fields of a shared program row."""
        with self._session_factory.begin() as session:
            program = session.get(Program, program_id)
            if program is None:
                return None
            program.confidence_label = label
            program.confidence_score = max(0.0, min(1.0, float(score)))
            session.flush()
            session.refresh(program)
            return program

    def get_effective_program(self, workspace_id: str, program_id: str) -> dict[str, Any] | None:
        """Return program data with this workspace's overrides and status applied.

        Override keys win over scraped values. Other workspaces are unaffected.
        """
        with self._session_factory() as session:
            link = session.scalar(
                select(WorkspaceProgram).where(
                    WorkspaceProgram.workspace_id == workspace_id,
                    WorkspaceProgram.program_id == program_id,
                )
            )
            if link is None:
                return None
            program = session.get(Program, program_id)
            if program is None:
                return None
            return self._effective_dict(program, link)

    def get_latest_profile(self, workspace_id: str) -> ApplicantProfileRow | None:
        with self._session_factory() as session:
            return session.scalar(
                select(ApplicantProfileRow)
                .where(ApplicantProfileRow.workspace_id == workspace_id)
                .order_by(ApplicantProfileRow.created_at.desc())
            )

    def list_workspace_programs(self, workspace_id: str) -> list[dict[str, Any]]:
        with self._session_factory() as session:
            rows = session.execute(
                select(Program, WorkspaceProgram)
                .join(WorkspaceProgram, WorkspaceProgram.program_id == Program.id)
                .where(WorkspaceProgram.workspace_id == workspace_id)
                .order_by(Program.institution, Program.program_name)
            ).all()
            return [self._effective_dict(program, link) for program, link in rows]

    @staticmethod
    def _effective_dict(program: Program, link: WorkspaceProgram) -> dict[str, Any]:
        data: dict[str, Any] = {
            "program_id": program.id,
            "canonical_url": program.canonical_url,
            "source_url": program.source_url,
            "institution": program.institution,
            "program_name": program.program_name,
            "degree": program.degree,
            "country": program.country,
            "funding_type": program.funding_type,
            "admission_deadline": program.admission_deadline,
            "funding_deadline": program.funding_deadline,
            "priority_deadline": program.priority_deadline,
            "cycle_status": program.cycle_status,
            "docs_and_essays": program.docs_and_essays_json or [],
            "evidence_snippet": program.evidence_snippet,
            "confidence_label": program.confidence_label,
            "confidence_score": program.confidence_score,
            "scraped_at": program.scraped_at,
            "snapshot_hash": program.snapshot_hash,
            "scraped_values": {
                "institution": program.institution,
                "program_name": program.program_name,
                "degree": program.degree,
                "country": program.country,
                "funding_type": program.funding_type,
                "admission_deadline": program.admission_deadline,
                "funding_deadline": program.funding_deadline,
                "priority_deadline": program.priority_deadline,
            },
            # Workspace-owned state
            "user_status": link.user_status,
            "manual_overrides": dict(link.manual_overrides_json or {}),
            "fit_score": link.fit_score,
            "score_breakdown": dict(link.score_breakdown_json or {}),
            "risk_tier": link.risk_tier,
            "recommended_start_date": link.recommended_start_date,
            "rank_position": link.rank_position,
        }
        for key, value in (link.manual_overrides_json or {}).items():
            data[key] = value
        return data

    # ── Change events ────────────────────────────────────────────────

    def list_change_events(self, program_id: str) -> list[ChangeEventRow]:
        with self._session_factory() as session:
            return list(
                session.scalars(
                    select(ChangeEventRow)
                    .where(ChangeEventRow.program_id == program_id)
                    .order_by(ChangeEventRow.detected_at)
                )
            )

    def list_workspace_change_events(
        self, workspace_id: str, *, since: datetime | None = None
    ) -> list[dict[str, Any]]:
        """Change events for programs linked to a workspace, newest first."""
        since_aware = _aware(since)
        with self._session_factory() as session:
            rows = session.execute(
                select(ChangeEventRow, Program)
                .join(Program, Program.id == ChangeEventRow.program_id)
                .join(WorkspaceProgram, WorkspaceProgram.program_id == Program.id)
                .where(WorkspaceProgram.workspace_id == workspace_id)
                .order_by(ChangeEventRow.detected_at.desc())
            ).all()
        events: list[dict[str, Any]] = []
        for event, program in rows:
            detected = _aware(event.detected_at)
            if since_aware is not None and (detected is None or detected < since_aware):
                continue
            events.append(
                {
                    "program_id": event.program_id,
                    "institution": program.institution,
                    "program_name": program.program_name,
                    "field_changed": event.field_changed,
                    "old_value": event.old_value,
                    "new_value": event.new_value,
                    "detected_at": detected.isoformat() if detected else None,
                }
            )
        return events

    # ── Scrape jobs ──────────────────────────────────────────────────

    def create_scrape_job(
        self, workspace_id: str, mode: ScrapeMode, target_count: int
    ) -> ScrapeJobRow:
        with self._session_factory.begin() as session:
            job = ScrapeJobRow(
                workspace_id=workspace_id,
                mode=mode.value,
                target_count=target_count,
                completed_count=0,
                status=ScrapeJobStatus.QUEUED.value,
                trace_log_json=[],
            )
            session.add(job)
            session.flush()
            return job

    def update_scrape_job(
        self,
        job_id: str,
        *,
        completed_count: int | None = None,
        status: ScrapeJobStatus | None = None,
        trace_log: list[dict[str, Any]] | None = None,
    ) -> ScrapeJobRow:
        with self._session_factory.begin() as session:
            job = session.get(ScrapeJobRow, job_id)
            if job is None:
                raise LookupError(f"Scrape job {job_id} not found")
            if completed_count is not None:
                job.completed_count = completed_count
            if status is not None:
                job.status = status.value
            if trace_log is not None:
                job.trace_log_json = trace_log
            session.flush()
            session.refresh(job)
            return job

    def get_scrape_job(self, job_id: str) -> ScrapeJobRow | None:
        with self._session_factory() as session:
            return session.get(ScrapeJobRow, job_id)

    def list_scrape_jobs(self, workspace_id: str, limit: int = 10) -> list[ScrapeJobRow]:
        with self._session_factory() as session:
            return list(
                session.scalars(
                    select(ScrapeJobRow)
                    .where(ScrapeJobRow.workspace_id == workspace_id)
                    .order_by(ScrapeJobRow.created_at.desc())
                    .limit(limit)
                )
            )
