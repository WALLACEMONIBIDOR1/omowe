"""Normalized snapshot hashing and change detection for tracked institutional pages.

Used by the scheduled change monitor (``scripts/run_change_monitor.py``) and by
the digest engine. A re-check fetches the tracked URL again, extracts a fresh
evidence-grounded record and lets the repository log ``change_events`` for the
fields that changed. Manual overrides and ``user_status`` are never touched.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any

from agent.extractor import extract_record
from agent.scraper import Scraper
from app.config import Settings, get_settings
from db.models import Program
from db.repository import Repository

SNAPSHOT_FIELDS = (
    "institution",
    "program_name",
    "degree",
    "country",
    "funding_type",
    "admission_deadline",
    "funding_deadline",
    "priority_deadline",
    "cycle_status",
    "docs_and_essays",
    "evidence_snippet",
)


def _text(value: Any) -> str:
    if value is None:
        return ""
    return " ".join(str(value).split())


def _date_text(value: Any) -> str:
    if value is None or value == "":
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value).strip()
    if "T" in text:
        text = text.split("T", 1)[0]
    return text


def _docs_list(value: Any) -> list[dict[str, Any]]:
    if isinstance(value, str):
        try:
            value = json.loads(value or "[]")
        except json.JSONDecodeError:
            value = []
    if not isinstance(value, list):
        return []
    normalized: list[dict[str, Any]] = []
    for item in value:
        if isinstance(item, dict):
            normalized.append(
                {
                    "item": _text(item.get("item")),
                    "kind": _text(item.get("kind")) or "other",
                    "required": bool(item.get("required", True)),
                    "evidence_snippet": _text(item.get("evidence_snippet")),
                }
            )
        else:
            normalized.append(
                {
                    "item": _text(item),
                    "kind": "other",
                    "required": True,
                    "evidence_snippet": "",
                }
            )
    return normalized


def program_to_dict(program: Any) -> dict[str, Any]:
    """Read snapshot fields from an ORM row, a Pydantic record or a plain dict."""
    if isinstance(program, dict):
        return dict(program)
    if hasattr(program, "model_dump"):
        return dict(program.model_dump(mode="python"))
    return {
        "institution": getattr(program, "institution", None),
        "program_name": getattr(program, "program_name", None),
        "degree": getattr(program, "degree", None),
        "country": getattr(program, "country", None),
        "funding_type": getattr(program, "funding_type", None),
        "admission_deadline": getattr(program, "admission_deadline", None),
        "funding_deadline": getattr(program, "funding_deadline", None),
        "priority_deadline": getattr(program, "priority_deadline", None),
        "cycle_status": getattr(program, "cycle_status", None),
        "docs_and_essays": getattr(program, "docs_and_essays_json", None),
        "evidence_snippet": getattr(program, "evidence_snippet", None),
    }


def normalize_snapshot(program: Any) -> dict[str, str]:
    """Canonical string form of the fields tracked for change detection."""
    data = program_to_dict(program)
    docs = data.get("docs_and_essays")
    if docs is None:
        docs = data.get("docs_and_essays_json")
    return {
        "institution": _text(data.get("institution")).casefold(),
        "program_name": _text(data.get("program_name")).casefold(),
        "degree": _text(data.get("degree")).casefold(),
        "country": _text(data.get("country")).casefold(),
        "funding_type": _text(data.get("funding_type")).casefold(),
        "admission_deadline": _date_text(data.get("admission_deadline")),
        "funding_deadline": _date_text(data.get("funding_deadline")),
        "priority_deadline": _date_text(data.get("priority_deadline")),
        "cycle_status": _text(data.get("cycle_status")).casefold(),
        "docs_and_essays": json.dumps(
            _docs_list(docs), sort_keys=True, ensure_ascii=False
        ).casefold(),
        "evidence_snippet": _text(data.get("evidence_snippet")),
    }


def _snapshot_json(normalized: dict[str, str]) -> str:
    return json.dumps(normalized, sort_keys=True, ensure_ascii=False)


def snapshot_hash(program: Any) -> str:
    """Stable SHA-256 hash of the normalized snapshot fields."""
    return hashlib.sha256(_snapshot_json(normalize_snapshot(program)).encode("utf-8")).hexdigest()


@dataclass
class FieldDiff:
    field_changed: str
    old_value: str | None
    new_value: str | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "field_changed": self.field_changed,
            "old_value": self.old_value,
            "new_value": self.new_value,
        }


def diff_snapshots(old: Any, new: Any) -> list[FieldDiff]:
    """Compare two program snapshots field by field."""
    old_norm = normalize_snapshot(old)
    new_norm = normalize_snapshot(new)
    diffs: list[FieldDiff] = []
    for name in SNAPSHOT_FIELDS:
        if old_norm[name] == new_norm[name]:
            continue
        diffs.append(
            FieldDiff(
                field_changed=name,
                old_value=old_norm[name] or None,
                new_value=new_norm[name] or None,
            )
        )
    return diffs


@dataclass
class RecheckResult:
    program_id: str
    canonical_url: str
    institution: str
    program_name: str
    status: str  # pending | unchanged | changed | no_record | failed
    changes: list[FieldDiff] = field(default_factory=list)
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "program_id": self.program_id,
            "canonical_url": self.canonical_url,
            "institution": self.institution,
            "program_name": self.program_name,
            "status": self.status,
            "changes": [change.to_dict() for change in self.changes],
            "error": self.error,
        }


def _base_result(program: Program, status: str) -> RecheckResult:
    return RecheckResult(
        program_id=program.id,
        canonical_url=program.canonical_url,
        institution=program.institution,
        program_name=program.program_name,
        status=status,
    )


async def _recheck_one(
    repo: Repository, scraper: Any, program: Program, today: date
) -> RecheckResult:
    result = _base_result(program, "unchanged")
    try:
        page = await scraper.fetch(program.source_url or program.canonical_url)
    except Exception as exc:  # one bad URL must not stop the monitor
        result.status = "failed"
        result.error = f"Fetch failed: {exc}"
        return result
    if not getattr(page, "ok", False):
        result.status = "failed"
        result.error = getattr(page, "error", None) or "No extractable text"
        return result
    extraction = extract_record(
        page,
        institution_hint=program.institution,
        program_hint=program.program_name,
        country_hint=program.country or None,
        today=today,
    )
    if extraction.record is None:
        result.status = "no_record"
        result.error = "; ".join(extraction.reasons) or "No evidence-grounded deadline"
        return result
    updates: dict[str, Any] = {"canonical_url": program.canonical_url}
    if not extraction.record.country and program.country:
        updates["country"] = program.country
    record = extraction.record.model_copy(update=updates)
    record = record.model_copy(update={"snapshot_hash": snapshot_hash(record)})
    try:
        _saved, events = repo.upsert_program(record)
    except Exception as exc:
        result.status = "failed"
        result.error = f"Save failed: {exc}"
        return result
    if events:
        result.status = "changed"
        result.changes = [
            FieldDiff(
                field_changed=event.field_changed,
                old_value=event.old_value,
                new_value=event.new_value,
            )
            for event in events
        ]
    return result


async def recheck_programs(
    repo: Repository,
    *,
    settings: Settings | None = None,
    scraper: Any | None = None,
    workspace_id: str | None = None,
    limit: int | None = None,
    dry_run: bool = False,
    today: date | None = None,
) -> list[RecheckResult]:
    """Re-fetch tracked URLs and log change events.

    ``dry_run`` returns the list of programs that would be checked and makes no
    network request. Per-URL errors are returned in the result list, never raised.
    """
    settings = settings or get_settings()
    today = today or datetime.now(UTC).date()
    programs = repo.list_tracked_programs(workspace_id=workspace_id, limit=limit)
    if dry_run:
        return [_base_result(program, "pending") for program in programs]
    results: list[RecheckResult] = []
    own_scraper: Scraper | None = None
    active_scraper = scraper
    try:
        if active_scraper is None:
            own_scraper = Scraper(settings)
            active_scraper = await own_scraper.__aenter__()
        for program in programs:
            results.append(await _recheck_one(repo, active_scraper, program, today))
    finally:
        if own_scraper is not None:
            await own_scraper.__aexit__(None, None, None)
    return results


def run_recheck_sync(**kwargs: Any) -> list[RecheckResult]:
    """Blocking wrapper for CLI scripts that are not async."""
    return asyncio.run(recheck_programs(**kwargs))
