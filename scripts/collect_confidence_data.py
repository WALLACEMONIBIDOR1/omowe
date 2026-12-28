"""Build the labeled extraction-confidence dataset from real job URLs.

Reads candidate, rejected and saved URLs from ``scrape_jobs.trace_log_json`` and
``programs`` in the local database, re-fetches each real page with the normal
Scraper (robots.txt + rate limits), runs the evidence-grounded extractor and
stores observable features + the extractor outcome as the label.

Usage:
    python -m scripts.collect_confidence_data --dry-run
    python -m scripts.collect_confidence_data
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from agent.extractor import derive_name_hints, extract_record
from agent.scraper import Scraper, canonicalize_url
from app.config import Settings, get_settings
from app.schemas import ConfidenceLabel
from ml.confidence_features import features_from_page, features_from_program
from ml.confidence_model import LABELS, artifacts_dir
from ml.train_confidence import DATASET_NAME


def _db_path(database_url: str) -> Path:
    if database_url.startswith("sqlite:///"):
        return Path(database_url.removeprefix("sqlite:///"))
    raise ValueError("This collector reads a local SQLite database URL only")


def collect_urls(db_path: Path) -> list[dict[str, str]]:
    """Unique real URLs from job traces and saved programs, with title hints."""
    con = sqlite3.connect(db_path)
    cur = con.cursor()
    by_url: dict[str, dict[str, str]] = {}

    def add(url: str, title: str = "", country: str = "", source: str = "") -> None:
        url = (url or "").strip()
        if not url.lower().startswith(("http://", "https://")):
            return
        key = canonicalize_url(url)
        entry = by_url.setdefault(
            key, {"url": key, "title": "", "country": "", "sources": ""}
        )
        if title and not entry["title"]:
            entry["title"] = title[:300]
        if country and not entry["country"]:
            entry["country"] = country
        sources = set(filter(None, entry["sources"].split(",")))
        if source:
            sources.add(source)
        entry["sources"] = ",".join(sorted(sources))

    for (trace,) in cur.execute("select trace_log_json from scrape_jobs"):
        for event in json.loads(trace or "[]"):
            stage = event.get("stage")
            data = event.get("data") or {}
            if stage == "candidates":
                for item in data.get("items") or []:
                    add(
                        str(item.get("url", "")),
                        str(item.get("title", "")),
                        str(item.get("country", "")),
                        "candidate",
                    )
            elif stage == "save":
                add(str(data.get("canonical_url") or data.get("url") or ""), source="saved")
            elif stage in {"fetch", "extract"} and event.get("level") == "warning":
                add(str(data.get("url") or ""), source="rejected")
    for (source_url,) in cur.execute("select source_url from programs"):
        add(str(source_url or ""), source="stored")
    con.close()
    return sorted(by_url.values(), key=lambda item: item["url"])


def _load_existing(path: Path) -> set[str]:
    if not path.exists():
        return set()
    done: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            done.add(canonicalize_url(str(json.loads(line).get("url", ""))))
        except json.JSONDecodeError:
            continue
    return done


async def collect(settings: Settings, db_path: Path, out_path: Path, limit: int | None) -> int:
    targets = collect_urls(db_path)
    existing = _load_existing(out_path)
    pending = [item for item in targets if item["url"] not in existing]
    if limit is not None:
        pending = pending[:limit]
    if not pending:
        print("No new URLs to collect.")
        return 0
    out_path.parent.mkdir(parents=True, exist_ok=True)
    today = datetime.now(UTC).date()
    written = 0

    async with Scraper(settings) as scraper:
        for index, item in enumerate(pending, start=1):
            page = await scraper.fetch(item["url"])
            if not page.ok:
                print(f"[{index}/{len(pending)}] skip {item['url']}: {page.error}")
                continue
            final_url = page.final_url or page.url
            institution_hint, program_hint = derive_name_hints(item["title"], final_url)
            result = extract_record(
                page,
                institution_hint=institution_hint,
                program_hint=program_hint,
                country_hint=item["country"] or None,
                today=today,
            )
            if result.record is not None:
                label = result.record.confidence_label.value
            else:
                label = ConfidenceLabel.VERIFY.value
            features = features_from_page(page, result, today=today)
            row: dict[str, Any] = {
                "url": final_url,
                "label": label,
                "features": features,
                "sources": item["sources"],
                "scraped_at": datetime.now(UTC).isoformat(),
                "is_pdf": page.is_pdf,
                "reasons": result.reasons,
                "has_record": result.record is not None,
                "record": (
                    {
                        "institution": result.record.institution,
                        "program_name": result.record.program_name,
                        "admission_deadline": (
                            result.record.admission_deadline.isoformat()
                            if result.record.admission_deadline
                            else None
                        ),
                        "funding_deadline": (
                            result.record.funding_deadline.isoformat()
                            if result.record.funding_deadline
                            else None
                        ),
                        "priority_deadline": (
                            result.record.priority_deadline.isoformat()
                            if result.record.priority_deadline
                            else None
                        ),
                        "cycle_status": result.record.cycle_status.value,
                    }
                    if result.record is not None
                    else None
                ),
            }
            with out_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            written += 1
            print(
                f"[{index}/{len(pending)}] {label} <- {item['url']} "
                f"({'pdf' if page.is_pdf else 'html'}, {len(page.text)} chars)"
            )
    return written


def stored_program_rows(db_path: Path, existing: set[str]) -> list[dict[str, Any]]:
    """Real saved programs whose page was not re-fetched; labels are stored extractor labels."""
    con = sqlite3.connect(db_path)
    con.row_factory = sqlite3.Row
    today = datetime.now(UTC).date()
    rows: list[dict[str, Any]] = []
    for raw in con.execute(
        "select source_url, canonical_url, institution, program_name, degree, funding_type, "
        "country, admission_deadline, funding_deadline, priority_deadline, cycle_status, "
        "docs_and_essays_json, evidence_snippet, confidence_label, confidence_score, "
        "scraped_at from programs"
    ):
        program = dict(raw)
        url = canonicalize_url(str(program.get("canonical_url") or program.get("source_url")))
        if not url or url in existing:
            continue
        try:
            docs = json.loads(program.get("docs_and_essays_json") or "[]")
        except json.JSONDecodeError:
            docs = []
        program["docs_and_essays"] = docs
        label = str(program.get("confidence_label") or ConfidenceLabel.VERIFY.value)
        if label not in LABELS:
            label = ConfidenceLabel.VERIFY.value
        features = features_from_program(program, today=today)
        rows.append(
            {
                "url": str(program.get("source_url") or url),
                "label": label,
                "features": features,
                "sources": "db_stored",
                "scraped_at": str(program.get("scraped_at") or datetime.now(UTC).isoformat()),
                "is_pdf": str(program.get("source_url") or url).lower().endswith(".pdf"),
                "reasons": [],
                "has_record": True,
                "record": {
                    "institution": program.get("institution"),
                    "program_name": program.get("program_name"),
                    "admission_deadline": program.get("admission_deadline"),
                    "funding_deadline": program.get("funding_deadline"),
                    "priority_deadline": program.get("priority_deadline"),
                    "cycle_status": program.get("cycle_status"),
                },
            }
        )
    con.close()
    return rows


def append_stored_programs(db_path: Path, out_path: Path) -> int:
    """Add saved real programs to the dataset when their URL is not collected yet."""
    existing = _load_existing(out_path)
    rows = stored_program_rows(db_path, existing)
    if not rows:
        return 0
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with out_path.open("a", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(f"[stored] {row['label']} <- {row['url']}")
    return len(rows)


def main() -> None:
    parser = argparse.ArgumentParser(description="Collect real labeled extraction samples")
    parser.add_argument("--db", type=Path, default=None, help="SQLite DB path")
    parser.add_argument("--out", type=Path, default=None, help="Output JSONL path")
    parser.add_argument("--limit", type=int, default=None, help="Max new URLs to fetch")
    parser.add_argument("--dry-run", action="store_true", help="Only list the URL counts")
    args = parser.parse_args()
    settings = get_settings()
    db_path = args.db or _db_path(settings.database_url)
    out_path = args.out or (artifacts_dir(settings) / DATASET_NAME)
    targets = collect_urls(db_path)
    existing = _load_existing(out_path)
    print(f"Real URLs found: {len(targets)} | already collected: {len(existing)}")
    if args.dry_run:
        sources: dict[str, int] = {}
        for item in targets:
            for source in item["sources"].split(","):
                sources[source] = sources.get(source, 0) + 1
        print("By source:", sources)
        return
    written = asyncio.run(collect(settings, db_path, out_path, args.limit))
    stored = append_stored_programs(db_path, out_path)
    print(f"Wrote {written} fetched + {stored} stored real labeled samples to {out_path}")


if __name__ == "__main__":
    main()
