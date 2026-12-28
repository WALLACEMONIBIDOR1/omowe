"""Deadline bottleneck clustering and submission workload risk forecasting.

- Workload Effort Score from real docs_and_essays requirements.
- Recommended Start Date: work backward from the earliest upcoming deadline.
- Bottleneck weeks: weekly deadline buckets plus DBSCAN dense-date clusters.
- Risk Tier (Low / Moderate / High): time left vs effort lead time, plus
  bottleneck-week pressure.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import numpy as np

from app.schemas import ConfidenceLabel, RiskTier

ESSAY_WEIGHT = 3.0
TEST_WEIGHT = 1.5
REFERENCE_WEIGHT = 1.5
TRANSCRIPT_WEIGHT = 1.0
CV_WEIGHT = 0.5
OTHER_WEIGHT = 0.5
VERIFY_BUFFER = 1.0
BASE_LEAD_DAYS = 7
LEAD_DAYS_PER_EFFORT = 4
MAX_LEAD_DAYS = 90
BOTTLENECK_MIN_DEADLINES = 2
DBSCAN_EPS_DAYS = 7
DBSCAN_MIN_SAMPLES = 2

RISK_ORDER = [RiskTier.LOW.value, RiskTier.MODERATE.value, RiskTier.HIGH.value]


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return date.fromisoformat(value[:10])
        except ValueError:
            return None
    return None


def _doc_weight(item: Any) -> float:
    if isinstance(item, dict):
        kind = str(item.get("kind") or "other").lower()
        name = str(item.get("item") or "").lower()
    else:
        kind = "other"
        name = str(item).lower()
    if kind == "essay":
        return ESSAY_WEIGHT
    if kind == "test":
        return TEST_WEIGHT
    if "reference" in name or "recommendation" in name:
        return REFERENCE_WEIGHT
    if "transcript" in name:
        return TRANSCRIPT_WEIGHT
    if name.strip() in {"cv", "cv / resume", "resume"} or "resume" in name:
        return CV_WEIGHT
    return OTHER_WEIGHT


def workload_effort_score(program: dict[str, Any]) -> float:
    """Raw effort score from real requirement items + a buffer for unverified rows."""
    docs = program.get("docs_and_essays") or program.get("docs_and_essays_json") or []
    effort = 0.0
    for item in docs:
        if isinstance(item, dict) and item.get("required") is False:
            continue
        effort += _doc_weight(item)
    confidence = str(program.get("confidence_label") or "")
    if confidence == ConfidenceLabel.VERIFY.value:
        effort += VERIFY_BUFFER
    return round(effort, 2)


def lead_days_for(effort_score: float) -> int:
    days = round(BASE_LEAD_DAYS + LEAD_DAYS_PER_EFFORT * effort_score)
    return int(min(max(days, BASE_LEAD_DAYS), MAX_LEAD_DAYS))


def upcoming_deadlines(program: dict[str, Any], today: date) -> list[tuple[str, date]]:
    """Return (deadline_type, date) pairs that are today or later."""
    found: list[tuple[str, date]] = []
    for kind in ("admission_deadline", "funding_deadline", "priority_deadline"):
        parsed = _as_date(program.get(kind))
        if parsed is not None and parsed >= today:
            found.append((kind, parsed))
    found.sort(key=lambda pair: pair[1])
    return found


def week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _bump_risk(tier: str) -> str:
    index = RISK_ORDER.index(tier)
    return RISK_ORDER[min(index + 1, len(RISK_ORDER) - 1)]


def cluster_deadlines(
    programs: list[dict[str, Any]], *, today: date | None = None
) -> list[dict[str, Any]]:
    """Group each program's earliest upcoming deadline into ISO weeks.

    Weeks with 2+ deadlines, or weeks that belong to a dense DBSCAN date
    cluster (within 7 days), are flagged as bottleneck weeks.
    """
    today = today or datetime.now(UTC).date()
    buckets: dict[date, dict[str, Any]] = {}
    points: list[tuple[date, str]] = []
    for program in programs:
        deadlines = upcoming_deadlines(program, today)
        if not deadlines:
            continue
        earliest = deadlines[0][1]
        key = week_start(earliest)
        bucket = buckets.setdefault(
            key,
            {
                "week_start": key.isoformat(),
                "iso_week": f"{key.isocalendar().year}-W{key.isocalendar().week:02d}",
                "deadline_count": 0,
                "total_effort": 0.0,
                "program_ids": [],
                "deadlines": [],
            },
        )
        program_id = str(program.get("program_id") or "")
        bucket["deadline_count"] += 1
        bucket["total_effort"] += workload_effort_score(program)
        bucket["program_ids"].append(program_id)
        bucket["deadlines"].append(earliest.isoformat())
        points.append((earliest, program_id))

    dense_weeks: set[date] = set()
    dense_points: list[tuple[date, str]] = []
    if len(points) >= DBSCAN_MIN_SAMPLES:
        ordinals = np.array([[float(day.toordinal())] for day, _ in points])
        from sklearn.cluster import DBSCAN

        labels = DBSCAN(eps=DBSCAN_EPS_DAYS, min_samples=DBSCAN_MIN_SAMPLES).fit_predict(ordinals)
        for (day, program_id), label in zip(points, labels, strict=True):
            if label != -1:
                dense_weeks.add(week_start(day))
                dense_points.append((day, program_id))

    weeks: list[dict[str, Any]] = []
    for key in sorted(buckets):
        bucket = buckets[key]
        bucket["total_effort"] = round(bucket["total_effort"], 2)
        bucket["bottleneck"] = (
            bucket["deadline_count"] >= BOTTLENECK_MIN_DEADLINES or key in dense_weeks
        )
        bucket["dense_cluster"] = key in dense_weeks
        weeks.append(bucket)
    return weeks


def forecast_program(
    program: dict[str, Any],
    *,
    today: date | None = None,
    bottleneck_weeks: set[date] | None = None,
) -> dict[str, Any]:
    """Return risk tier, recommended start date and effort for one program."""
    today = today or datetime.now(UTC).date()
    bottleneck_weeks = bottleneck_weeks or set()
    deadlines = upcoming_deadlines(program, today)
    effort = workload_effort_score(program)
    lead_days = lead_days_for(effort)
    if not deadlines:
        return {
            "risk_tier": RiskTier.LOW.value,
            "recommended_start_date": None,
            "earliest_deadline": None,
            "deadline_type": None,
            "effort_score": effort,
            "lead_days": lead_days,
            "bottleneck_week": False,
            "reason": "No upcoming deadline",
        }
    deadline_type, earliest = deadlines[0]
    days_left = (earliest - today).days
    if days_left < lead_days * 0.5:
        tier = RiskTier.HIGH.value
        reason = f"{days_left} days left for {lead_days}-day workload"
    elif days_left < lead_days:
        tier = RiskTier.MODERATE.value
        reason = f"{days_left} days left for {lead_days}-day workload"
    else:
        tier = RiskTier.LOW.value
        reason = f"{days_left} days left, lead time {lead_days} days"
    in_bottleneck = week_start(earliest) in bottleneck_weeks
    if in_bottleneck:
        tier = _bump_risk(tier)
        reason += "; deadline falls in a bottleneck week"
    start = max(today, earliest - timedelta(days=lead_days))
    return {
        "risk_tier": tier,
        "recommended_start_date": start,
        "earliest_deadline": earliest,
        "deadline_type": deadline_type,
        "effort_score": effort,
        "lead_days": lead_days,
        "bottleneck_week": in_bottleneck,
        "reason": reason,
    }


def forecast_programs(
    programs: list[dict[str, Any]], *, today: date | None = None
) -> dict[str, Any]:
    """Cluster deadlines and forecast every program in one call."""
    today = today or datetime.now(UTC).date()
    weeks = cluster_deadlines(programs, today=today)
    bottleneck_weeks = {
        date.fromisoformat(week["week_start"]) for week in weeks if week["bottleneck"]
    }
    per_program: dict[str, dict[str, Any]] = {}
    for program in programs:
        program_id = str(program.get("program_id") or "")
        forecast = forecast_program(
            program, today=today, bottleneck_weeks=bottleneck_weeks
        )
        per_program[program_id] = forecast
    return {
        "today": today.isoformat(),
        "weeks": weeks,
        "bottleneck_weeks": [week for week in weeks if week["bottleneck"]],
        "programs": per_program,
    }
