"""Slice 1 verification CLI.

Fetches 5 real institutional scholarship / funding pages, extracts
evidence-grounded records, stores them in SQLite and prints the result.

Usage:
    python -m scripts.verify_slice1
    python -m scripts.verify_slice1 --urls URL1 URL2 URL3 URL4 URL5
    python -m scripts.verify_slice1 --dry-run
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import date

from agent.extractor import extract_record, verify_evidence
from agent.scraper import Scraper, canonicalize_url
from app.config import Settings, get_settings
from app.schemas import ExtractionResult
from db.repository import Repository, make_engine

# Five real, public institutional pages with dated scholarship/funding deadlines.
DEFAULT_URLS = [
    "https://www.uow.edu.au/research/graduate-research/scholarships/",
    "https://www.ucl.ac.uk/social-historical-sciences/news/2026/nov/"
    "phd-scholarship-application-and-nomination-deadlines-january-2027",
    "https://www.reading.ac.uk/ready-to-study/study/Fees-and-funding/scholarships/"
    "postgraduate-scholarships",
    "https://www.vanderbilt.edu/financialaid/deadlines/",
    "https://www.csus.edu/apply/financial-aid-scholarships/_internal/_documents/"
    "2026-2027-fa-dates-and-deadlines.pdf",
]


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Omowe Slice 1 verification")
    parser.add_argument("--urls", nargs="+", help="Override the default 5 verification URLs")
    parser.add_argument(
        "--dry-run", action="store_true", help="Show the plan without network calls"
    )
    parser.add_argument("--db", default=None, help="Database URL (defaults to DATABASE_URL)")
    parser.add_argument(
        "--owner-email",
        default=None,
        help="Workspace owner email (defaults to EMAIL_FROM or local owner)",
    )
    return parser.parse_args()


def _print_summary(results: list[tuple[str, ExtractionResult, bool]]) -> None:
    print("\n=== Slice 1 verification results ===")
    for url, result, stored in results:
        record = result.record
        print(f"\nURL: {url}")
        if record is None:
            print(f"  STATUS: REJECTED / SKIPPED — {'; '.join(result.reasons) or 'unknown'}")
            continue
        print(f"  institution           : {record.institution}")
        print(f"  program_name          : {record.program_name}")
        print(f"  degree / country      : {record.degree} / {record.country}")
        print(f"  funding_type          : {record.funding_type.value}")
        print(f"  admission_deadline    : {record.admission_deadline}")
        print(f"  funding_deadline      : {record.funding_deadline}")
        print(f"  priority_deadline     : {record.priority_deadline}")
        print(f"  cycle_status          : {record.cycle_status.value}")
        confidence = f"{record.confidence_label.value} ({record.confidence_score})"
        print(f"  confidence            : {confidence}")
        print(f"  source_url            : {record.source_url}")
        print(f"  scraped_at            : {record.scraped_at.isoformat()}")
        print(f"  evidence_verified     : {result.evidence_verified}")
        print(f"  evidence_snippet      : {record.evidence_snippet[:160]!r}")
        print(f"  docs_and_essays       : {len(record.docs_and_essays)} item(s)")
        print(f"  stored_in_db          : {stored}")


async def _run(urls: list[str], settings: Settings) -> list[tuple[str, ExtractionResult, bool]]:
    results: list[tuple[str, ExtractionResult, bool]] = []
    async with Scraper(settings) as scraper:
        pages = await scraper.fetch_many(urls)
    repo = Repository(make_engine(settings.database_url))
    repo.init_db()
    owner_email = (settings.email_from or "local-owner@omowe.local").strip().lower()
    workspace = repo.get_or_create_workspace(owner_email)

    for page in pages:
        extraction = extract_record(page)
        stored = False
        if extraction.record is not None and page.ok:
            # Evidence must be verbatim in the fetched text before storing.
            extraction.evidence_verified = verify_evidence(
                extraction.record.evidence_snippet, page.text
            )
            if extraction.evidence_verified:
                record = extraction.record.model_copy(
                    update={"canonical_url": canonicalize_url(page.final_url or page.url)}
                )
                extraction.record = record
                repo.upsert_program(record, workspace_id=workspace.id)
                stored = True
        results.append((page.url, extraction, stored))
    return results


def main() -> int:
    args = _parse_args()
    settings = get_settings()
    if args.db:
        settings = settings.model_copy(update={"database_url": args.db})
    urls = args.urls or DEFAULT_URLS

    if args.dry_run:
        print("=== Omowe Slice 1 dry run ===")
        print("Settings:", settings.status_summary())
        print("Target database:", settings.database_url)
        print("Planned URLs:")
        for url in urls:
            print("  -", url)
        print("Steps: robots check -> fetch -> parse text -> extract -> evidence check -> store")
        return 0

    results = asyncio.run(_run(urls, settings))
    _print_summary(results)
    stored_count = sum(1 for _, _, ok in results if ok)
    print(f"\nStored {stored_count}/{len(urls)} evidence-verified records.")
    print("Today:", date.today().isoformat())
    return 0 if stored_count == len(urls) else 1


if __name__ == "__main__":
    sys.exit(main())
