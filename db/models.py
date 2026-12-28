"""SQLAlchemy 2.x schema for Omowe. Portable across SQLite and PostgreSQL."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime

from sqlalchemy import (
    JSON,
    Boolean,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _uuid() -> str:
    return str(uuid.uuid4())


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Workspace(Base):
    __tablename__ = "workspaces"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    owner_email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    email_verified: Mapped[bool] = mapped_column(Boolean, default=False)
    digest_freq: Mapped[str] = mapped_column(String(16), default="weekly")
    email_verification_token: Mapped[str | None] = mapped_column(String(128), nullable=True)
    email_verification_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_digest_sent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    profiles: Mapped[list[ApplicantProfileRow]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    workspace_programs: Mapped[list[WorkspaceProgram]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    scrape_jobs: Mapped[list[ScrapeJobRow]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )


class ApplicantProfileRow(Base):
    __tablename__ = "applicant_profiles"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    raw_chat_history: Mapped[list] = mapped_column(JSON, default=list)
    structured_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    workspace: Mapped[Workspace] = relationship(back_populates="profiles")


class Program(Base):
    __tablename__ = "programs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    canonical_url: Mapped[str] = mapped_column(String(2048), unique=True, index=True)
    source_url: Mapped[str] = mapped_column(String(2048))
    institution: Mapped[str] = mapped_column(String(255))
    program_name: Mapped[str] = mapped_column(String(512))
    degree: Mapped[str] = mapped_column(String(64), default="unspecified")
    country: Mapped[str] = mapped_column(String(128), default="")
    funding_type: Mapped[str] = mapped_column(String(32), default="unspecified")
    admission_deadline: Mapped[date | None] = mapped_column(Date, nullable=True)
    funding_deadline: Mapped[date | None] = mapped_column(Date, nullable=True)
    priority_deadline: Mapped[date | None] = mapped_column(Date, nullable=True)
    cycle_status: Mapped[str] = mapped_column(String(32), default="unknown")
    docs_and_essays_json: Mapped[list] = mapped_column(JSON, default=list)
    evidence_snippet: Mapped[str] = mapped_column(Text)
    confidence_label: Mapped[str] = mapped_column(String(32), default="Verify Manually")
    confidence_score: Mapped[float] = mapped_column(Float, default=0.0)
    scraped_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    snapshot_hash: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    workspace_programs: Mapped[list[WorkspaceProgram]] = relationship(
        back_populates="program", cascade="all, delete-orphan"
    )
    change_events: Mapped[list[ChangeEventRow]] = relationship(
        back_populates="program", cascade="all, delete-orphan"
    )


class WorkspaceProgram(Base):
    __tablename__ = "workspace_programs"
    __table_args__ = (UniqueConstraint("workspace_id", "program_id", name="uq_workspace_program"),)

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    program_id: Mapped[str] = mapped_column(
        ForeignKey("programs.id", ondelete="CASCADE"), index=True
    )
    manual_overrides_json: Mapped[dict] = mapped_column(JSON, default=dict)
    user_status: Mapped[str] = mapped_column(String(32), default="maybe")
    fit_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    score_breakdown_json: Mapped[dict] = mapped_column(JSON, default=dict)
    risk_tier: Mapped[str | None] = mapped_column(String(32), nullable=True)
    recommended_start_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    rank_position: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    workspace: Mapped[Workspace] = relationship(back_populates="workspace_programs")
    program: Mapped[Program] = relationship(back_populates="workspace_programs")


class ScrapeJobRow(Base):
    __tablename__ = "scrape_jobs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    workspace_id: Mapped[str] = mapped_column(
        ForeignKey("workspaces.id", ondelete="CASCADE"), index=True
    )
    mode: Mapped[str] = mapped_column(String(16), default="quick")
    target_count: Mapped[int] = mapped_column(Integer, default=0)
    completed_count: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(32), default="queued")
    trace_log_json: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow
    )

    workspace: Mapped[Workspace] = relationship(back_populates="scrape_jobs")


class ChangeEventRow(Base):
    __tablename__ = "change_events"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    program_id: Mapped[str] = mapped_column(
        ForeignKey("programs.id", ondelete="CASCADE"), index=True
    )
    field_changed: Mapped[str] = mapped_column(String(64))
    old_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    new_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    detected_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow)

    program: Mapped[Program] = relationship(back_populates="change_events")
