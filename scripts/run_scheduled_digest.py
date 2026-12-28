"""Send due daily / bidaily / weekly email digests through Gmail SMTP.

Called by the GitHub Actions cron workflow and safe to run by hand:

    python -m scripts.run_scheduled_digest --dry-run
    python -m scripts.run_scheduled_digest
"""

from __future__ import annotations

import argparse
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.config import Settings, get_settings
from db.repository import Repository, make_engine
from exports import digest


def _resolve_db_url(args: argparse.Namespace, settings: Settings) -> str:
    if args.db:
        return f"sqlite:///{Path(args.db).expanduser()}"
    return settings.database_url


def _resolve_now(value: str | None) -> datetime:
    if not value:
        return datetime.now(UTC)
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def run_scheduled(
    repo: Repository,
    *,
    now: datetime | None = None,
    dry_run: bool = False,
    settings: Settings | None = None,
    sender: digest.Sender | None = None,
    workspace_id: str | None = None,
) -> list[dict[str, Any]]:
    """Process every verified workspace whose digest frequency is due.

    Never sends to an unverified address. A failed send for one workspace is
    recorded in the result list and does not stop the remaining workspaces.
    """
    settings = settings or get_settings()
    now_aware = now or datetime.now(UTC)
    workspaces = (
        [repo.get_workspace(workspace_id)] if workspace_id is not None else repo.list_workspaces()
    )
    results: list[dict[str, Any]] = []
    for workspace in workspaces:
        if workspace is None:
            results.append({"workspace_id": workspace_id, "status": "not_found"})
            continue
        entry: dict[str, Any] = {
            "workspace_id": workspace.id,
            "owner_email": workspace.owner_email,
            "digest_freq": workspace.digest_freq,
        }
        if not workspace.email_verified:
            entry["status"] = "skipped_unverified"
            results.append(entry)
            continue
        if not digest.digest_due(workspace.digest_freq, workspace.last_digest_sent_at, now_aware):
            entry["status"] = "not_due"
            results.append(entry)
            continue
        if not dry_run and not digest.email_configured(settings) and sender is None:
            entry["status"] = "skipped_email_not_configured"
            results.append(entry)
            continue
        content = digest.build_workspace_digest(repo, workspace, now=now_aware)
        entry["subject"] = content.subject
        entry["counts"] = content.counts
        if dry_run:
            entry["status"] = "would_send"
            results.append(entry)
            continue
        try:
            (sender or digest.send_html_email)(
                workspace.owner_email, content.subject, content.html
            )
        except digest.DigestError as exc:
            entry["status"] = "failed"
            entry["error"] = str(exc)
            results.append(entry)
            continue
        repo.mark_digest_sent(workspace.id, now_aware)
        entry["status"] = "sent"
        results.append(entry)
    return results


def main() -> None:
    parser = argparse.ArgumentParser(description="Send due Omowe email digests via Gmail SMTP")
    parser.add_argument("--db", type=Path, default=None, help="SQLite DB path override")
    parser.add_argument("--workspace-id", default=None, help="Only this workspace")
    parser.add_argument("--now", default=None, help="ISO timestamp override (testing)")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be sent")
    args = parser.parse_args()
    settings = get_settings()
    repo = Repository(make_engine(_resolve_db_url(args, settings)))
    repo.init_db()
    results = run_scheduled(
        repo,
        now=_resolve_now(args.now),
        dry_run=args.dry_run,
        settings=settings,
        workspace_id=args.workspace_id,
    )
    mode = "Dry run" if args.dry_run else "Scheduled digest"
    print(f"{mode}: {len(results)} workspace(s) checked")
    for entry in results:
        line = f"- {entry.get('owner_email') or entry.get('workspace_id')}: {entry['status']}"
        if entry.get("subject"):
            line += f" | {entry['subject']}"
        if entry.get("error"):
            line += f" | error: {entry['error']}"
        print(line)
    counts: dict[str, int] = {}
    for entry in results:
        counts[entry["status"]] = counts.get(entry["status"], 0) + 1
    print(f"Summary: {counts}")


if __name__ == "__main__":
    main()
