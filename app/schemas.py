"""Pydantic v2 contracts shared across the Omowe agent, DB and export layers."""

from __future__ import annotations

from datetime import UTC, date, datetime
from enum import StrEnum
from typing import Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


def utcnow() -> datetime:
    return datetime.now(UTC)


class FundingType(StrEnum):
    FULL = "full"
    PARTIAL = "partial"
    SELF = "self"
    UNSPECIFIED = "unspecified"


class CycleStatus(StrEnum):
    OPEN = "open"
    CLOSING_SOON = "closing_soon"
    CLOSED = "closed"
    STALE = "stale"
    UNKNOWN = "unknown"


class ConfidenceLabel(StrEnum):
    HIGH = "High Confidence"
    VERIFY = "Verify Manually"
    STALE = "Stale Cycle"


class UserStatus(StrEnum):
    SHORTLIST = "shortlist"
    MAYBE = "maybe"
    SKIP = "skip"
    APPLIED = "applied"
    SUBMITTED = "submitted"


class RiskTier(StrEnum):
    LOW = "Low"
    MODERATE = "Moderate"
    HIGH = "High"


class ScrapeMode(StrEnum):
    QUICK = "quick"
    DEEP = "deep"


class ScrapeJobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    COMPLETED = "completed"
    PARTIAL = "partial"
    FAILED = "failed"


class DigestFrequency(StrEnum):
    DAILY = "daily"
    BIDaily = "bidaily"  # noqa: N815 - literal value must stay "bidaily"
    WEEKLY = "weekly"


class ChoiceTier(BaseModel):
    """One ranked preference tier (first, second or third choice)."""

    model_config = ConfigDict(extra="forbid")

    field: str = ""
    degree: str = ""
    country: str = ""
    notes: str = ""


class ApplicantProfile(BaseModel):
    """Structured constraints extracted from the Profiler Agent chat."""

    model_config = ConfigDict(extra="forbid")

    choices: list[str] = Field(
        default_factory=list, description="Preferred degree levels or fields (free text)"
    )
    first_choice: ChoiceTier | None = None
    second_choice: ChoiceTier | None = None
    third_choice: ChoiceTier | None = None
    gpa: float | None = Field(default=None, ge=0.0, le=5.0)
    gpa_scale: float = Field(default=4.0, ge=1.0, le=5.0)
    strengths: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    countries: list[str] = Field(default_factory=list)
    funding_need: FundingType = FundingType.UNSPECIFIED
    waivers: list[str] = Field(default_factory=list, description="Test waivers the user needs")
    target_min: int = Field(default=3, ge=1, le=150)
    target_max: int = Field(default=10, ge=1, le=150)
    targets_set: bool = Field(
        default=False, description="True when the user stated a target program count range"
    )

    @field_validator("target_max")
    @classmethod
    def _max_not_below_min(cls, value: int, info: Any) -> int:
        target_min = info.data.get("target_min")
        if target_min is not None and value < target_min:
            raise ValueError("target_max must be greater than or equal to target_min")
        return value

    @model_validator(mode="after")
    def _mark_explicit_target(self) -> Self:
        if self.target_min != 3 or self.target_max != 10:
            self.targets_set = True
        return self


# Fields a user may override for one workspace. Re-scrapes never touch these.
MANUAL_OVERRIDE_FIELDS: frozenset[str] = frozenset(
    {
        "institution",
        "program_name",
        "degree",
        "country",
        "funding_type",
        "admission_deadline",
        "funding_deadline",
        "priority_deadline",
    }
)
DATE_OVERRIDE_FIELDS: frozenset[str] = frozenset(
    {"admission_deadline", "funding_deadline", "priority_deadline"}
)


class ChatMessage(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: Literal["system", "user", "assistant"]
    content: str


class ProfilerTurn(BaseModel):
    """Result of one Profiler Agent turn."""

    model_config = ConfigDict(extra="forbid")

    reply: str
    profile: ApplicantProfile
    missing_fields: list[str] = Field(default_factory=list)
    ready: bool = False


class PlannedQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    tier: int = Field(ge=1, le=3)
    field: str = ""
    degree: str = ""
    country: str = ""
    funding: FundingType = FundingType.UNSPECIFIED
    domain_hint: str = ""
    source_kind: Literal["university", "government", "foundation", "general"] = "general"
    priority: float = 0.0
    max_results: int = Field(default=8, ge=1, le=20)


class WorkspaceCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    owner_email: str = Field(min_length=3, max_length=320)

    @field_validator("owner_email")
    @classmethod
    def _valid_email(cls, value: str) -> str:
        email = value.strip().lower()
        if "@" not in email or email.startswith("@") or email.endswith("@"):
            raise ValueError("owner_email must be a valid email address")
        return email


class ProfilerTurnRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(min_length=1, max_length=4000)


class JobCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    workspace_id: str
    mode: ScrapeMode
    target_count: int | None = Field(default=None, ge=1, le=150)


class WorkspaceProgramPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_status: UserStatus | None = None
    manual_overrides: dict[str, Any] | None = None


class FitWeights(BaseModel):
    """User-adjustable hybrid fit weights (normalized before scoring)."""

    model_config = ConfigDict(extra="forbid")

    semantic_similarity: float = Field(default=0.35, ge=0.0, le=10.0)
    gpa_margin: float = Field(default=0.10, ge=0.0, le=10.0)
    funding_match: float = Field(default=0.20, ge=0.0, le=10.0)
    country_match: float = Field(default=0.15, ge=0.0, le=10.0)
    waiver_compatibility: float = Field(default=0.05, ge=0.0, le=10.0)
    choice_tier: float = Field(default=0.15, ge=0.0, le=10.0)

    @model_validator(mode="after")
    def _positive_total(self) -> Self:
        if sum(self.model_dump().values()) <= 0:
            raise ValueError("At least one fit weight must be greater than zero")
        return self


class RescoreRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    weights: FitWeights | None = None
    feedback_alpha: float | None = Field(default=None, ge=0.0, le=1.0)


class WorkspaceSettingsPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")

    digest_freq: DigestFrequency


class EmailVerifyConfirmRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    token: str = Field(min_length=4, max_length=128)


class DocsAndEssayItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item: str
    kind: Literal["document", "essay", "test", "other"] = "other"
    required: bool = True
    evidence_snippet: str = ""


class ScoreBreakdown(BaseModel):
    semantic_similarity: float = 0.0
    gpa_margin: float = 0.0
    funding_match: float = 0.0
    country_match: float = 0.0
    waiver_compatibility: float = 0.0
    choice_tier: float = 0.0
    final_score: float = 0.0
    weights: dict[str, float] = Field(default_factory=dict)


class ProgramRecord(BaseModel):
    """A real, evidence-grounded scholarship / program record.

    Deadlines are always kept apart: admission, funding and priority.
    """

    model_config = ConfigDict(extra="forbid")

    source_url: str
    canonical_url: str
    institution: str
    program_name: str
    degree: str = "unspecified"
    country: str = ""
    funding_type: FundingType = FundingType.UNSPECIFIED
    admission_deadline: date | None = None
    funding_deadline: date | None = None
    priority_deadline: date | None = None
    cycle_status: CycleStatus = CycleStatus.UNKNOWN
    docs_and_essays: list[DocsAndEssayItem] = Field(default_factory=list)
    evidence_snippet: str = Field(min_length=1)
    confidence_label: ConfidenceLabel = ConfidenceLabel.VERIFY
    confidence_score: float = Field(default=0.0, ge=0.0, le=1.0)
    scraped_at: datetime = Field(default_factory=utcnow)
    snapshot_hash: str = ""


class ChangeEvent(BaseModel):
    program_id: str
    field_changed: str
    old_value: str | None = None
    new_value: str | None = None
    detected_at: datetime = Field(default_factory=utcnow)


class ScrapeJob(BaseModel):
    id: str
    workspace_id: str
    mode: ScrapeMode
    target_count: int
    completed_count: int = 0
    status: ScrapeJobStatus = ScrapeJobStatus.QUEUED
    trace_log: list[dict[str, Any]] = Field(default_factory=list)
    created_at: datetime = Field(default_factory=utcnow)


class FetchedPage(BaseModel):
    """Raw result of fetching one URL (HTML or PDF)."""

    model_config = ConfigDict(extra="forbid")

    url: str
    final_url: str = ""
    status_code: int | None = None
    content_type: str = ""
    is_pdf: bool = False
    title: str = ""
    site_name: str = ""
    text: str = ""
    fetched_at: datetime = Field(default_factory=utcnow)
    robots_allowed: bool = True
    error: str | None = None

    @property
    def ok(self) -> bool:
        return self.error is None and bool(self.text.strip())


class SearchResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = ""
    url: str
    snippet: str = ""
    provider: str = ""


class ExtractionResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_url: str
    record: ProgramRecord | None = None
    evidence_verified: bool = False
    rejected_deadlines: list[str] = Field(default_factory=list)
    reasons: list[str] = Field(default_factory=list)
