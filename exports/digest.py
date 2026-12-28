"""HTML digest renderer and Gmail SMTP sender for Omowe alerts.

- Same renderer feeds the in-app preview and real emails, so preview matches send.
- Email goes out only through Gmail SMTP (smtplib + STARTTLS on port 587).
- Workspaces must verify their owner email before a digest is sent.
"""

from __future__ import annotations

import html
import secrets
import smtplib
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from email.message import EmailMessage
from typing import Any

from app.config import Settings, get_settings
from db.repository import Repository
from ml.clustering import forecast_programs

DIGEST_FREQ_HOURS: dict[str, int] = {"daily": 24, "bidaily": 48, "weekly": 168}
DEFAULT_FREQ_HOURS = 168
PREVIEW_CHANGE_WINDOW_DAYS = 14
DEADLINE_KINDS = (
    ("admission_deadline", "Admission"),
    ("funding_deadline", "Funding"),
    ("priority_deadline", "Priority"),
)
CYCLE_LABELS = {
    "open": "Open",
    "closing_soon": "Closing soon",
    "closed": "Closed",
    "stale": "Stale cycle",
    "unknown": "Unknown",
}

Sender = Callable[[str, str, str], None]


class DigestError(RuntimeError):
    pass


def _e(value: Any) -> str:
    if value is None:
        return ""
    return html.escape(str(value), quote=True)


def _as_datetime(value: datetime | str | None) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, str):
        try:
            value = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError:
            return None
    if not isinstance(value, datetime):
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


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


def email_configured(settings: Settings | None = None) -> bool:
    settings = settings or get_settings()
    return settings.email_configured()


def digest_due(
    digest_freq: str, last_sent_at: datetime | None, now: datetime
) -> bool:
    """True when a workspace is due for its daily / bidaily / weekly digest."""
    hours = DIGEST_FREQ_HOURS.get(str(digest_freq), DEFAULT_FREQ_HOURS)
    now_aware = _as_datetime(now) or datetime.now(UTC)
    last = _as_datetime(last_sent_at)
    if last is None:
        return True
    return now_aware - last >= timedelta(hours=hours)


def generate_verification_token() -> str:
    return secrets.token_urlsafe(24)


def _included_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [row for row in rows if str(row.get("user_status") or "") != "skip"]


def _deadline_items(rows: list[dict[str, Any]], today: date) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for row in rows:
        for field_name, label in DEADLINE_KINDS:
            deadline = _as_date(row.get(field_name))
            if deadline is None:
                continue
            items.append(
                {
                    "program_id": row.get("program_id"),
                    "institution": row.get("institution") or "",
                    "program_name": row.get("program_name") or "",
                    "deadline_type": label,
                    "deadline_field": field_name,
                    "deadline_date": deadline,
                    "days_remaining": (deadline - today).days,
                    "cycle_status": CYCLE_LABELS.get(
                        str(row.get("cycle_status") or "unknown"), "Unknown"
                    ),
                    "risk_tier": row.get("risk_tier"),
                    "confidence_label": row.get("confidence_label"),
                    "source_url": row.get("source_url") or "",
                }
            )
    items.sort(key=lambda item: (item["deadline_date"], item["institution"]))
    return items


def _recent_changes(
    events: list[dict[str, Any]], since: datetime | None
) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    for event in events:
        detected = _as_datetime(event.get("detected_at"))
        if since is not None and (detected is None or detected < since):
            continue
        kept.append(event)
    return kept


def _days_label(days: int) -> str:
    if days < 0:
        return f"Passed {abs(days)} day(s) ago"
    if days == 0:
        return "Due today"
    return f"{days} day(s) left"


def _render_digest(
    *,
    owner_email: str,
    rows: list[dict[str, Any]],
    now: datetime | None = None,
    since: datetime | None = None,
    change_events: list[dict[str, Any]] | None = None,
) -> tuple[str, dict[str, Any]]:
    now_aware = _as_datetime(now) or datetime.now(UTC)
    today = now_aware.date()
    included = _included_rows(rows)
    forecast = forecast_programs(included, today=today)
    per_program = forecast.get("programs") or {}
    deadlines = _deadline_items(included, today)
    upcoming = [item for item in deadlines if item["days_remaining"] >= 0]
    next_30 = [item for item in upcoming if item["days_remaining"] <= 30]
    priority = [item for item in upcoming if item["deadline_field"] == "priority_deadline"]
    bottleneck_weeks = forecast.get("bottleneck_weeks") or []

    risk_counts: dict[str, int] = {}
    high_risk: list[dict[str, Any]] = []
    for row in included:
        program_id = str(row.get("program_id") or "")
        program_forecast = per_program.get(program_id) or {}
        tier = str(program_forecast.get("risk_tier") or row.get("risk_tier") or "Unknown")
        risk_counts[tier] = risk_counts.get(tier, 0) + 1
        if tier == "High":
            high_risk.append(
                {
                    "institution": row.get("institution") or "",
                    "program_name": row.get("program_name") or "",
                    "reason": program_forecast.get("reason") or "",
                    "recommended_start_date": program_forecast.get("recommended_start_date"),
                }
            )

    since_aware = _as_datetime(since)
    changes = _recent_changes(change_events or [], since_aware)

    counts: dict[str, Any] = {
        "programs_total": len(rows),
        "programs_included": len(included),
        "upcoming_deadlines": len(upcoming),
        "deadlines_next_30": len(next_30),
        "priority_deadlines": len(priority),
        "bottleneck_weeks": len(bottleneck_weeks),
        "high_risk": len(high_risk),
        "risk_counts": risk_counts,
        "recent_changes": len(changes),
    }

    def render_deadline_rows(items: list[dict[str, Any]]) -> str:
        if not items:
            return '<tr><td colspan="6" class="muted">No upcoming deadlines found.</td></tr>'
        blocks: list[str] = []
        for item in items:
            source = str(item["source_url"])
            link = (
                f'<a href="{_e(source)}">official page</a>'
                if source.lower().startswith(("http://", "https://"))
                else ""
            )
            blocks.append(
                "<tr>"
                f"<td><strong>{_e(item['institution'])}</strong><br>"
                f"<span class=\"muted\">{_e(item['program_name'])}</span></td>"
                f"<td>{_e(item['deadline_type'])}</td>"
                f"<td>{_e(item['deadline_date'].isoformat())}</td>"
                f"<td>{_e(_days_label(item['days_remaining']))}</td>"
                f"<td>{_e(item['cycle_status'])}</td>"
                f"<td>{_e(item['risk_tier'] or '—')} {link}</td>"
                "</tr>"
            )
        return "".join(blocks)

    bottleneck_html = ""
    if bottleneck_weeks:
        bottleneck_rows = []
        for week in bottleneck_weeks:
            bottleneck_rows.append(
                "<tr>"
                f"<td>{_e(week.get('week_start'))} ({_e(week.get('iso_week'))})</td>"
                f"<td>{_e(week.get('deadline_count'))}</td>"
                f"<td>{_e(week.get('total_effort'))}</td>"
                "</tr>"
            )
        bottleneck_html = (
            '<table><thead><tr><th>Bottleneck week</th><th>Deadlines</th>'
            "<th>Total effort</th></tr></thead><tbody>"
            + "".join(bottleneck_rows)
            + "</tbody></table>"
        )
    else:
        bottleneck_html = '<p class="muted">No bottleneck weeks in the upcoming calendar.</p>'

    if high_risk:
        high_risk_items = "".join(
            "<li><strong>"
            + _e(item["institution"])
            + " — "
            + _e(item["program_name"])
            + "</strong>"
            + (f": {_e(item['reason'])}" if item["reason"] else "")
            + "</li>"
            for item in high_risk
        )
        high_risk_html = f"<ul>{high_risk_items}</ul>"
    else:
        high_risk_html = '<p class="muted">No high-risk programs right now.</p>'

    if changes:
        change_rows = "".join(
            "<tr>"
            f"<td>{_e(str(event.get('detected_at') or '')[:16].replace('T', ' '))}</td>"
            f"<td>{_e(event.get('institution'))} — {_e(event.get('program_name'))}</td>"
            f"<td>{_e(event.get('field_changed'))}</td>"
            f"<td>{_e(event.get('old_value') or '—')}</td>"
            f"<td>{_e(event.get('new_value') or '—')}</td>"
            "</tr>"
            for event in changes
        )
        changes_html = (
            "<table><thead><tr><th>Detected</th><th>Program</th><th>Field</th>"
            "<th>Old value</th><th>New value</th></tr></thead><tbody>"
            + change_rows
            + "</tbody></table>"
        )
    else:
        changes_html = '<p class="muted">No changes detected in this period.</p>'

    risk_text = ", ".join(
        f"{_e(tier)}: {_e(count)}" for tier, count in sorted(risk_counts.items())
    )
    body = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<title>Omowe Digest</title>
<style>
body {{ font-family: Arial, Helvetica, sans-serif; color: #1f2933; margin: 0; padding: 24px; }}
h1 {{ font-size: 22px; margin: 0 0 4px; }}
h2 {{ font-size: 16px; margin: 24px 0 8px; border-bottom: 1px solid #d9e2ec; padding-bottom: 4px; }}
table {{ border-collapse: collapse; width: 100%; font-size: 13px; }}
th {{ text-align: left; background: #1f4e78; color: #ffffff; padding: 6px; }}
td {{ border-bottom: 1px solid #d9e2ec; padding: 6px; vertical-align: top; }}
.muted {{ color: #627d98; }}
.summary td {{ border: none; padding: 4px 12px 4px 0; }}
.note {{ font-size: 12px; color: #627d98; margin-top: 24px; }}
</style>
</head>
<body>
<h1>Omowe Digest</h1>
<p class="muted">For {_e(owner_email)} · {_e(today.isoformat())}</p>
<table class="summary">
<tr>
<td><strong>Programs</strong><br>{_e(counts['programs_included'])} tracked</td>
<td><strong>Deadlines in 30 days</strong><br>{_e(counts['deadlines_next_30'])}</td>
<td><strong>Priority deadlines</strong><br>{_e(counts['priority_deadlines'])}</td>
<td><strong>Bottleneck weeks</strong><br>{_e(counts['bottleneck_weeks'])}</td>
<td><strong>Recent changes</strong><br>{_e(counts['recent_changes'])}</td>
</tr>
</table>

<h2>Upcoming deadlines and days remaining</h2>
<table>
<thead><tr><th>Program</th><th>Deadline</th><th>Date</th><th>Time left</th>
<th>Cycle</th><th>Risk</th></tr></thead>
<tbody>{render_deadline_rows(upcoming)}</tbody>
</table>

<h2>Priority deadlines</h2>
<table>
<thead><tr><th>Program</th><th>Deadline</th><th>Date</th><th>Time left</th>
<th>Cycle</th><th>Risk</th></tr></thead>
<tbody>{render_deadline_rows(priority)}</tbody>
</table>

<h2>Bottleneck and workload risk alerts</h2>
<p>Risk tiers: {risk_text or 'no scored programs yet'}</p>
{bottleneck_html}
{high_risk_html}

<h2>Recent changes on tracked pages</h2>
{changes_html}

<p class="note">Fit scores are transparent hybrid scores, not admission probabilities.
Deadlines come from fetched official pages with a verbatim evidence snippet. Always
verify on the official page before you apply.</p>
</body>
</html>"""
    return body, counts


def render_digest_html(
    *,
    owner_email: str,
    rows: list[dict[str, Any]],
    now: datetime | None = None,
    since: datetime | None = None,
    change_events: list[dict[str, Any]] | None = None,
) -> str:
    body, _counts = _render_digest(
        owner_email=owner_email, rows=rows, now=now, since=since, change_events=change_events
    )
    return body


@dataclass
class DigestContent:
    subject: str
    html: str
    counts: dict[str, Any] = field(default_factory=dict)
    digest_freq: str = "weekly"
    due: bool = True
    generated_at: str = ""


def build_workspace_digest(
    repo: Repository,
    workspace: Any,
    *,
    now: datetime | None = None,
    since: datetime | None = None,
) -> DigestContent:
    """Assemble the preview/send content for one workspace from the database."""
    now_aware = _as_datetime(now) or datetime.now(UTC)
    since_aware = _as_datetime(since)
    if since_aware is None:
        since_aware = _as_datetime(workspace.last_digest_sent_at)
    if since_aware is None:
        since_aware = now_aware - timedelta(days=PREVIEW_CHANGE_WINDOW_DAYS)
    rows = repo.list_workspace_programs(workspace.id)
    events = repo.list_workspace_change_events(workspace.id, since=since_aware)
    body, counts = _render_digest(
        owner_email=workspace.owner_email,
        rows=rows,
        now=now_aware,
        since=since_aware,
        change_events=events,
    )
    subject = (
        f"Omowe digest: {counts['deadlines_next_30']} deadline(s) in the next 30 days"
    )
    if counts["bottleneck_weeks"]:
        subject += f" · {counts['bottleneck_weeks']} bottleneck week(s)"
    return DigestContent(
        subject=subject,
        html=body,
        counts=counts,
        digest_freq=str(workspace.digest_freq or "weekly"),
        due=digest_due(workspace.digest_freq, workspace.last_digest_sent_at, now_aware),
        generated_at=now_aware.isoformat(),
    )


# ── Gmail SMTP sending ───────────────────────────────────────────────


def build_message(
    to_email: str,
    subject: str,
    html_body: str,
    *,
    settings: Settings | None = None,
    text_body: str | None = None,
) -> EmailMessage:
    settings = settings or get_settings()
    if not settings.email_configured():
        raise DigestError(
            "Gmail SMTP is not configured. Set EMAIL_FROM, SMTP_USER and SMTP_PASSWORD."
        )
    sender = settings.email_from.strip() or settings.smtp_user.strip()
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = sender
    message["To"] = to_email.strip()
    message.set_content(
        text_body
        or "This Omowe digest is an HTML email. Open it in a mail viewer that shows HTML."
    )
    message.add_alternative(html_body, subtype="html")
    return message


def send_message(message: EmailMessage, *, settings: Settings | None = None) -> None:
    """Send one message through Gmail SMTP with STARTTLS on port 587."""
    settings = settings or get_settings()
    if not settings.email_configured():
        raise DigestError(
            "Gmail SMTP is not configured. Set EMAIL_FROM, SMTP_USER and SMTP_PASSWORD."
        )
    try:
        with smtplib.SMTP(
            settings.smtp_host,
            settings.smtp_port,
            timeout=settings.smtp_timeout_seconds,
        ) as server:
            server.ehlo()
            server.starttls()
            server.ehlo()
            server.login(settings.smtp_user, settings.smtp_password)
            server.send_message(message)
    except (smtplib.SMTPException, OSError) as exc:
        raise DigestError(f"Gmail SMTP send failed: {exc}") from exc


def send_html_email(
    to_email: str,
    subject: str,
    html_body: str,
    *,
    settings: Settings | None = None,
) -> None:
    settings = settings or get_settings()
    message = build_message(to_email, subject, html_body, settings=settings)
    send_message(message, settings=settings)


def render_verification_html(owner_email: str, token: str, expires_minutes: int) -> str:
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Verify your Omowe email</title></head>
<body style="font-family: Arial, Helvetica, sans-serif; color: #1f2933;">
<h2>Verify your Omowe email</h2>
<p>Enter this code in Omowe to confirm {_e(owner_email)} and turn on email digests:</p>
<p style="font-size: 22px; font-weight: bold; letter-spacing: 1px;">{_e(token)}</p>
<p>The code expires in {_e(expires_minutes)} minutes.
If you did not request it, ignore this email.</p>
</body></html>"""


def send_verification_email(
    to_email: str,
    token: str,
    *,
    settings: Settings | None = None,
    expires_minutes: int | None = None,
    sender: Sender | None = None,
) -> None:
    settings = settings or get_settings()
    minutes = expires_minutes or settings.email_verification_minutes
    subject = "Verify your Omowe email"
    body = render_verification_html(to_email, token, minutes)
    (sender or send_html_email)(to_email, subject, body)


def send_test_digest(
    repo: Repository,
    workspace: Any,
    *,
    now: datetime | None = None,
    sender: Sender | None = None,
) -> DigestContent:
    """Send the current digest to the verified owner email. Does not change the schedule."""
    if not workspace.email_verified:
        raise DigestError("Verify your email before sending digests.")
    content = build_workspace_digest(repo, workspace, now=now)
    (sender or send_html_email)(workspace.owner_email, content.subject, content.html)
    return content
