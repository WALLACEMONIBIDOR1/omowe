"""Standards-compliant .ics calendar export with 30/14/3-day VALARM reminders.

Events cover the four separate dates kept for each program: admission deadline,
funding deadline, priority deadline and the ML-calculated recommended start date.
Users can export all shortlisted programs or one selected row.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

from icalendar import Alarm, Calendar, Event

from db.repository import Repository

DEADLINE_EVENTS = (
    ("admission_deadline", "Admission deadline", "Admission"),
    ("funding_deadline", "Funding deadline", "Funding"),
    ("priority_deadline", "Priority deadline", "Priority"),
    ("recommended_start_date", "Recommended start date", "Start"),
)
ALARM_DAYS = (30, 14, 3)
DEFAULT_STATUSES = ("shortlist",)
EVIDENCE_PREVIEW_CHARS = 240


class CalendarError(RuntimeError):
    pass


def _as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value.strip():
        try:
            return date.fromisoformat(value.strip()[:10])
        except ValueError:
            return None
    return None


def _as_aware(value: datetime | None) -> datetime:
    if value is None:
        return datetime.now(UTC)
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def select_rows(
    rows: list[dict[str, Any]],
    *,
    program_id: str | None = None,
    statuses: tuple[str, ...] = DEFAULT_STATUSES,
) -> list[dict[str, Any]]:
    """Return one selected row, or all rows whose status is in ``statuses``."""
    if program_id is not None:
        return [row for row in rows if str(row.get("program_id") or "") == program_id]
    wanted = set(statuses)
    return [row for row in rows if str(row.get("user_status") or "") in wanted]


def _event_description(
    row: dict[str, Any], label: str, deadline: date, deadline_type: str
) -> str:
    lines = [
        f"{label} for {row.get('institution') or 'Unknown institution'} — "
        f"{row.get('program_name') or 'Program'}",
        f"Date: {deadline.isoformat()} ({deadline_type})",
        f"Cycle status: {row.get('cycle_status') or 'unknown'}",
        f"Confidence: {row.get('confidence_label') or 'Verify Manually'}",
    ]
    if row.get("risk_tier"):
        lines.append(f"Deadline workload risk: {row.get('risk_tier')}")
    if row.get("source_url"):
        lines.append(f"Official source: {row.get('source_url')}")
    snippet = " ".join(str(row.get("evidence_snippet") or "").split())
    if snippet:
        if len(snippet) > EVIDENCE_PREVIEW_CHARS:
            snippet = snippet[: EVIDENCE_PREVIEW_CHARS - 3].rstrip() + "..."
        lines.append(f"Evidence: {snippet}")
    lines.append("Verify on the official page before you apply.")
    return "\n".join(lines)


def build_ics(
    rows: list[dict[str, Any]],
    *,
    program_id: str | None = None,
    statuses: tuple[str, ...] = DEFAULT_STATUSES,
    now: datetime | None = None,
    calendar_name: str = "Omowe Deadlines",
) -> str:
    """Return an RFC 5545 calendar string with VALARM alarms at 30, 14 and 3 days."""
    calendar = Calendar()
    calendar.add("prodid", "-//Omowe//Scholarship Tracker//EN")
    calendar.add("version", "2.0")
    calendar.add("calscale", "GREGORIAN")
    calendar.add("method", "PUBLISH")
    calendar.add("x-wr-calname", calendar_name)

    stamp = _as_aware(now)
    for row in select_rows(rows, program_id=program_id, statuses=statuses):
        program_key = str(row.get("program_id") or "program")
        institution = str(row.get("institution") or "Unknown institution").strip()
        program_name = str(row.get("program_name") or "Program").strip()
        source_url = str(row.get("source_url") or "").strip()
        for field, label, kind in DEADLINE_EVENTS:
            deadline = _as_date(row.get(field))
            if deadline is None:
                continue
            event = Event()
            slug = kind.lower().replace(" ", "-")
            event.add("uid", f"{program_key}-{slug}@omowe")
            event.add("dtstamp", stamp)
            event.add("dtstart", deadline)
            event.add("dtend", deadline + timedelta(days=1))
            event.add("summary", f"{institution} — {program_name}: {label}")
            event.add("description", _event_description(row, label, deadline, kind))
            if source_url.lower().startswith(("http://", "https://")):
                event.add("url", source_url)
            event.add("categories", ["Omowe", kind])
            for days in ALARM_DAYS:
                alarm = Alarm()
                alarm.add("action", "DISPLAY")
                alarm.add(
                    "description",
                    f"{institution} — {program_name}: {label} in {days} days "
                    f"({deadline.isoformat()})",
                )
                alarm.add("trigger", timedelta(days=-days))
                event.add_component(alarm)
            calendar.add_component(event)
    return calendar.to_ical().decode("utf-8")


def export_workspace_ics(
    repo: Repository,
    workspace_id: str,
    *,
    program_id: str | None = None,
    statuses: tuple[str, ...] = DEFAULT_STATUSES,
    now: datetime | None = None,
) -> str:
    rows = repo.list_workspace_programs(workspace_id)
    return build_ics(rows, program_id=program_id, statuses=statuses, now=now)
