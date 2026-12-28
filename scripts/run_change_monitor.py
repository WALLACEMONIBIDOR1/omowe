"""Re-check tracked program URLs and log change_events when pages change.

Runs with the normal Scraper (robots.txt + per-domain delays). Per-URL errors
are reported and skipped; manual overrides and user_status are never touched.

    python -m scripts.run_change_monitor --dry-run
    python -m scripts.run_change_monitor
"""

from __future__ import annotations

import argparse
import asyncio
from pathlib import Path

from agent.differ import RecheckResult, recheck_programs
from app.config import Settings, get_settings
from db.repository import Repository, make_engine


def _resolve_db_url(args: argparse.Namespace, settings: Settings) -> str:
    if args.db:
        return f"sqlite:///{Path(args.db).expanduser()}"
    return settings.database_url


def summarize(results: list[RecheckResult]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Re-check tracked scholarship URLs")
    parser.add_argument("--db", type=Path, default=None, help="SQLite DB path override")
    parser.add_argument("--workspace-id", default=None, help="Only programs in this workspace")
    parser.add_argument("--limit", type=int, default=None, help="Max tracked URLs to check")
    parser.add_argument("--dry-run", action="store_true", help="List tracked URLs, no fetch")
    args = parser.parse_args()
    settings = get_settings()
    repo = Repository(make_engine(_resolve_db_url(args, settings)))
    repo.init_db()
    results = asyncio.run(
        recheck_programs(
            repo,
            settings=settings,
            workspace_id=args.workspace_id,
            limit=args.limit,
            dry_run=args.dry_run,
        )
    )
    mode = "Dry run" if args.dry_run else "Change monitor"
    print(f"{mode}: {len(results)} tracked URL(s)")
    for result in results:
        line = (
            f"- [{result.status}] {result.institution} — "
            f"{result.program_name}: {result.canonical_url}"
        )
        if result.changes:
            fields = ", ".join(change.field_changed for change in result.changes)
            line += f" | changed: {fields}"
        if result.error:
            line += f" | {result.error}"
        print(line)
    print(f"Summary: {summarize(results)}")


if __name__ == "__main__":
    main()
