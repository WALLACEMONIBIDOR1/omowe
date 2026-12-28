"""Observable feature extraction for the extraction-confidence classifier.

Features come only from what was actually fetched and extracted:
domain type, explicit cycle year, structured vs prose date, stale-cycle keywords,
HTML vs PDF, evidence snippet match ratio, deadline count and docs count.

No synthetic data. Works on a ``FetchedPage`` + ``ExtractionResult`` during
training, and on stored ``Program``-like dicts at runtime.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from typing import Any
from urllib.parse import urlsplit

from app.schemas import ExtractionResult, FetchedPage

FEATURE_NAMES: list[str] = [
    "official_domain",
    "aggregator_domain",
    "explicit_target_year",
    "structured_date",
    "stale_keyword",
    "is_pdf",
    "evidence_verified",
    "snippet_length_ratio",
    "deadline_type_count",
    "days_to_earliest_deadline",
    "deadline_in_past",
    "docs_count",
    "title_present",
    "upcoming_deadline",
]

OFFICIAL_SUFFIXES = (
    ".edu",
    ".ac.uk",
    ".ac.nz",
    ".ac.ie",
    ".ac.jp",
    ".ac.za",
    ".ac.in",
    ".edu.au",
    ".edu.ca",
    ".edu.sg",
    ".edu.hk",
    ".gov",
    ".gc.ca",
    ".gouv.qc.ca",
    ".europa.eu",
    ".edu.pk",
    ".edu.ng",
    ".edu.gh",
    ".ac.ke",
)
OFFICIAL_HOST_CONTAINS = ("canada.ca", "daad.de", "vanier.gc.ca", "erasmus-plus.ec.europa.eu")
AGGREGATOR_HINTS = (
    "blog",
    "opportunities",
    "scholarship",
    "scholarships",
    "studyabroad",
    "study-abroad",
    "edx",
    "coursera",
    "guide",
    "finder",
    "topuniversities",
    "prospects",
)
STALE_KEYWORDS = (
    "closed",
    "no longer accepting",
    "no longer available",
    "expired",
    "past deadline",
    "deadline has passed",
    "applications have closed",
    "programme has ended",
    "program has ended",
    "archived",
    "last year",
)
DEADLINE_CUE = re.compile(
    r"\b(deadline|due date|closes?|closing|apply by|submit(?:ted)? by|last date)\b",
    re.IGNORECASE,
)
EXPLICIT_YEAR_RE = re.compile(r"\b(20\d{2})\b")
STRUCTURED_DATE_RE = re.compile(
    r"\b(?:20\d{2}-\d{2}-\d{2}|(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?\s+\d{1,2}(?:st|nd|rd|th)?,?\s+20\d{2})\b",
    re.IGNORECASE,
)


def _host(url: str) -> str:
    return urlsplit(url).netloc.lower().split(":")[0].removeprefix("www.")


def is_official_domain(url: str) -> bool:
    host = _host(url)
    if host.endswith(OFFICIAL_SUFFIXES):
        return True
    return any(part in host for part in OFFICIAL_HOST_CONTAINS)


def is_aggregator_domain(url: str) -> bool:
    host = _host(url)
    if not host or is_official_domain(url):
        return False
    return any(hint in host for hint in AGGREGATOR_HINTS)


def has_stale_keyword(text: str) -> bool:
    lowered = (text or "").lower()
    return any(keyword in lowered for keyword in STALE_KEYWORDS)


def extract_features(
    *,
    url: str,
    text: str,
    is_pdf: bool,
    snippet: str,
    docs_count: int,
    deadlines: list[date],
    evidence_verified: bool,
    has_title: bool = True,
    today: date | None = None,
) -> dict[str, float]:
    """Compute the fixed feature vector used by the confidence classifier."""
    today = today or datetime.now(UTC).date()
    focus = f"{snippet}\n{(text or '')[:3000]}"
    years = {int(y) for y in EXPLICIT_YEAR_RE.findall(focus)}
    explicit_target_year = any(y >= today.year for y in years)
    structured_date = bool(STRUCTURED_DATE_RE.search(snippet or ""))
    stale_keyword = has_stale_keyword(focus)
    future = [d for d in deadlines if d >= today]
    past = [d for d in deadlines if d < today]
    if future:
        days = min((min(future) - today).days, 365) / 365.0
    else:
        days = 0.0
    return {
        "official_domain": float(is_official_domain(url)),
        "aggregator_domain": float(is_aggregator_domain(url)),
        "explicit_target_year": float(explicit_target_year),
        "structured_date": float(structured_date),
        "stale_keyword": float(stale_keyword),
        "is_pdf": float(is_pdf),
        "evidence_verified": float(evidence_verified),
        "snippet_length_ratio": min(len(snippet or "") / 300.0, 1.0),
        "deadline_type_count": min(len(deadlines), 3) / 3.0,
        "days_to_earliest_deadline": days,
        "deadline_in_past": float(bool(past) and not future),
        "docs_count": min(docs_count, 6) / 6.0,
        "title_present": float(has_title),
        "upcoming_deadline": float(bool(future)),
    }


def features_from_page(
    page: FetchedPage, result: ExtractionResult, today: date | None = None
) -> dict[str, float]:
    """Features for one fetched page and its extraction outcome."""
    record = result.record
    deadlines: list[date] = []
    snippet = ""
    docs_count = 0
    evidence_verified = bool(result.evidence_verified)
    if record is not None:
        deadlines = [
            d
            for d in (record.admission_deadline, record.funding_deadline, record.priority_deadline)
            if d is not None
        ]
        snippet = record.evidence_snippet
        docs_count = len(record.docs_and_essays)
    return extract_features(
        url=page.final_url or page.url,
        text=page.text,
        is_pdf=page.is_pdf,
        snippet=snippet,
        docs_count=docs_count,
        deadlines=deadlines,
        evidence_verified=evidence_verified,
        has_title=bool(page.title),
        today=today,
    )


def features_from_program(program: dict[str, Any], today: date | None = None) -> dict[str, float]:
    """Features for a stored program dict (effective row or DB row)."""
    raw_deadlines = [
        program.get("admission_deadline"),
        program.get("funding_deadline"),
        program.get("priority_deadline"),
    ]
    deadlines: list[date] = []
    for value in raw_deadlines:
        if isinstance(value, date) and not isinstance(value, datetime):
            deadlines.append(value)
        elif isinstance(value, str) and value:
            try:
                deadlines.append(date.fromisoformat(value[:10]))
            except ValueError:
                continue
    snippet = str(program.get("evidence_snippet") or "")
    docs = program.get("docs_and_essays") or program.get("docs_and_essays_json") or []
    url = str(program.get("source_url") or program.get("canonical_url") or "")
    return extract_features(
        url=url,
        text=str(program.get("evidence_snippet") or ""),
        is_pdf=url.lower().split("?")[0].endswith(".pdf"),
        snippet=snippet,
        docs_count=len(docs) if isinstance(docs, list) else 0,
        deadlines=deadlines,
        evidence_verified=bool(snippet.strip()),
        has_title=bool(program.get("program_name")),
        today=today,
    )


def feature_row(features: dict[str, float]) -> list[float]:
    return [float(features.get(name, 0.0)) for name in FEATURE_NAMES]
