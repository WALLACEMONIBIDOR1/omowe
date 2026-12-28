"""Evidence-grounded extraction of deadlines, cycle status and requirements.

Rules:
- Admission, funding and priority deadlines are always kept separate.
- Every deadline must keep a verbatim evidence snippet from the fetched text.
- A record without an evidence-verified deadline is rejected.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime
from urllib.parse import urlsplit

from agent.scraper import normalize_text, text_hash
from app.schemas import (
    ConfidenceLabel,
    CycleStatus,
    DocsAndEssayItem,
    ExtractionResult,
    FetchedPage,
    FundingType,
    ProgramRecord,
)

<<<<<<< HEAD
DOMAIN_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9.-]*\.[a-z]{2,}$", re.IGNORECASE)
FILENAME_EXTENSIONS = (".pdf", ".html", ".htm", ".aspx", ".php", ".docx", ".doc", ".txt")
TITLE_SEPARATORS = (" | ", " – ", " — ", " - ", ": ")

=======
>>>>>>> freebuff/slice-1-scholarship-verification-plan
MONTHS: dict[str, int] = {
    "january": 1, "jan": 1,
    "february": 2, "feb": 2,
    "march": 3, "mar": 3,
    "april": 4, "apr": 4,
    "may": 5,
    "june": 6, "jun": 6,
    "july": 7, "jul": 7,
    "august": 8, "aug": 8,
    "september": 9, "sep": 9, "sept": 9,
    "october": 10, "oct": 10,
    "november": 11, "nov": 11,
    "december": 12, "dec": 12,
}
_MONTH_ALT = "|".join(sorted(MONTHS, key=len, reverse=True))

DATE_PATTERNS = [
    # January 15, 2027 / Jan 15 2027 / January 15th, 2027
    re.compile(
        rf"\b(?P<month>{_MONTH_ALT})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?,?\s*(?P<year>20\d{{2}})\b",
        re.IGNORECASE,
    ),
    # 15 January 2027 / 15th Jan, 2027
    re.compile(
        rf"\b(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<month>{_MONTH_ALT})\.?,?\s+(?P<year>20\d{{2}})\b",
        re.IGNORECASE,
    ),
    # 2027-01-15
    re.compile(r"\b(?P<iso>20\d{2}-\d{2}-\d{2})\b"),
    # Month day without a year (year is inferred later)
    re.compile(
        rf"\b(?P<month>{_MONTH_ALT})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\b(?!,?\s*20\d{{2}})",
        re.IGNORECASE,
    ),
    # Day month without a year
    re.compile(
        rf"\b(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\s+(?P<month>{_MONTH_ALT})\.?\b(?!,?\s*20\d{{2}})",
        re.IGNORECASE,
    ),
]

DEADLINE_CUE = re.compile(
    r"\b(deadline|due date|due|closes?|closing|close|apply by|submit(?:ted)? by|"
    r"applications? (?:close|due|must be (?:received|submitted))|last date)\b",
    re.IGNORECASE,
)
PRIORITY_CUE = re.compile(r"\bpriority\b", re.IGNORECASE)
FUNDING_CUE = re.compile(
    r"\b(funding|scholarship|fellowship|financial aid|bursary|grant|award|stipend)\b",
    re.IGNORECASE,
)
ADMISSION_CUE = re.compile(
    r"\b(admission|application|apply|programme|program|enrol|entry|register)\b",
    re.IGNORECASE,
)

CATEGORY_CUES: list[tuple[str, re.Pattern[str]]] = [
    ("priority", PRIORITY_CUE),
    ("funding", FUNDING_CUE),
    ("admission", ADMISSION_CUE),
]

DOC_RULES: list[tuple[str, str, re.Pattern[str]]] = [
    ("document", "Transcripts", re.compile(r"\btranscripts?\b", re.IGNORECASE)),
    (
        "document",
        "Recommendation letters",
        re.compile(r"\b(recommendation|reference) letters?\b|\breferees?\b", re.IGNORECASE),
    ),
    ("document", "CV / resume", re.compile(r"\b(cv|resume|curriculum vitae)\b", re.IGNORECASE)),
    (
        "essay",
        "Personal statement / statement of purpose",
        re.compile(
            r"\b(personal statement|statement of purpose|application statement)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "essay",
        "Research proposal",
        re.compile(r"\bresearch proposal\b", re.IGNORECASE),
    ),
    (
        "test",
        "English language test (TOEFL / IELTS)",
        re.compile(r"\b(toefl|ielts|english (?:language )?(?:proficiency|test))\b", re.IGNORECASE),
    ),
    ("test", "GRE / GMAT", re.compile(r"\b(gre|gmat)\b", re.IGNORECASE)),
]

COUNTRY_BY_TLD: dict[str, str] = {
    ".edu": "United States",
    ".ac.uk": "United Kingdom",
    ".edu.au": "Australia",
    ".ac.nz": "New Zealand",
    ".ac.ie": "Ireland",
    ".edu.ca": "Canada",
<<<<<<< HEAD
    ".ca": "Canada",
=======
>>>>>>> freebuff/slice-1-scholarship-verification-plan
    ".ac.jp": "Japan",
    ".edu.sg": "Singapore",
    ".edu.hk": "Hong Kong",
    ".ac.za": "South Africa",
    ".ac.in": "India",
    ".de": "Germany",
    ".nl": "Netherlands",
    ".fr": "France",
    ".ch": "Switzerland",
    ".se": "Sweden",
    ".dk": "Denmark",
    ".no": "Norway",
    ".fi": "Finland",
}


def verify_evidence(snippet: str, text: str) -> bool:
    """True when the snippet appears verbatim (whitespace-normalized) in the text."""
    needle = normalize_text(snippet)
    if not needle:
        return False
    return needle in normalize_text(text)


def parse_date_match(match: re.Match[str], today: date | None = None) -> date | None:
    """Parse one date regex match. Infer the year when it is missing."""
    today = today or datetime.now(UTC).date()
    groups = match.groupdict()
    try:
        if groups.get("iso"):
            return date.fromisoformat(groups["iso"])
        month_key = (groups.get("month") or "").lower().rstrip(".")
        month = MONTHS.get(month_key)
        day = int(groups["day"])
        if month is None or not 1 <= day <= 31:
            return None
        year_raw = groups.get("year")
        if year_raw:
            return date(int(year_raw), month, day)
        candidate = date(today.year, month, day)
        if candidate < today:
            candidate = date(today.year + 1, month, day)
        return candidate
    except ValueError:
        return None


def _split_sentences(text: str) -> list[str]:
    sentences: list[str] = []
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        for chunk in re.split(r"(?<=[.!?;])\s+", line):
            chunk = chunk.strip()
            if chunk:
                sentences.append(chunk)
    return sentences


def _find_dates(sentence: str, today: date) -> list[tuple[int, int, date]]:
    found: list[tuple[int, int, date]] = []
    for pattern in DATE_PATTERNS:
        for match in pattern.finditer(sentence):
            parsed = parse_date_match(match, today)
            if parsed is None:
                continue
            # Skip overlaps with higher-priority (more specific) patterns.
            if any(not (match.end() <= s or match.start() >= e) for s, e, _ in found):
                continue
            found.append((match.start(), match.end(), parsed))
    return found


def _classify_deadline(sentence: str, date_start: int) -> str:
    """Pick the deadline category closest to the date, preferring priority > funding."""
    window = sentence[max(0, date_start - 120) : date_start]
    best: tuple[int, int, str] | None = None
    for rank, (category, cue) in enumerate(CATEGORY_CUES):
        for match in cue.finditer(window):
            candidate = (match.end(), -rank, category)
            if best is None or candidate > best:
                best = candidate
    if best is not None:
        return best[2]
    if FUNDING_CUE.search(sentence) and not ADMISSION_CUE.search(sentence):
        return "funding"
    if PRIORITY_CUE.search(sentence):
        return "priority"
    return "admission"


def _infer_funding_type(text: str) -> FundingType:
    lowered = text.lower()
    if re.search(
        r"\b(fully funded|full funding|full scholarship|full tuition|covers? full|"
        r"full cost of|all tuition|full award)\b",
        lowered,
    ):
        return FundingType.FULL
    if re.search(
        r"\b(partial (?:funding|scholarship|tuition)|tuition waiver|partially funded|"
        r"fee waiver|stipend only)\b",
        lowered,
    ):
        return FundingType.PARTIAL
    return FundingType.UNSPECIFIED


def _infer_degree(text: str) -> str:
    lowered = text.lower()
    if re.search(r"\b(phd|ph\.d|doctora?l?|doctorate)\b", lowered):
        return "PhD / Doctoral"
    if re.search(r"\b(master|masters|msc|m\.sc|ma\b|m\.a\.|ms\b|m\.s\.|mba)\b", lowered):
        return "Master's"
    if re.search(r"\b(undergraduate|bachelor|bsc|ba\b)\b", lowered):
        return "Undergraduate"
    return "unspecified"


def _infer_country(url: str) -> str:
    host = urlsplit(url).netloc.lower().split(":")[0]
    for suffix, country in sorted(COUNTRY_BY_TLD.items(), key=lambda kv: -len(kv[0])):
        if host.endswith(suffix):
            return country
    return ""


def _host(url: str) -> str:
    return urlsplit(url).netloc.lower().split(":")[0].removeprefix("www.")


<<<<<<< HEAD
def is_weak_name(name: str) -> bool:
    """True for bare domains, URLs, and PDF/file names that are poor display names."""
    text = (name or "").strip()
    if not text:
        return True
    lowered = text.lower()
    if DOMAIN_NAME_RE.match(lowered):
        return True
    if lowered.startswith(("http://", "https://")) or "/" in lowered:
        return True
    if " " not in text and lowered.endswith(FILENAME_EXTENSIONS):
        return True
    return False


def derive_name_hints(title: str, url: str) -> tuple[str | None, str | None]:
    """Derive (institution_hint, program_hint) from a search result title and URL.

    Hints are used by extract_record only when the page-derived name is weak
    (for example a PDF filename or a bare domain).
    """
    title = (title or "").strip()
    host = _host(url) or None
    institution: str | None = None
    program: str | None = None
    for separator in TITLE_SEPARATORS:
        if separator in title:
            left, right = title.split(separator, 1)
            left = left.strip()
            right = right.strip()
            if 2 < len(left) <= 250 and not is_weak_name(left):
                program = left
            if 2 < len(right) < 80 and not is_weak_name(right):
                institution = right
            break
    if institution is None:
        institution = host
    if program is None and title and not is_weak_name(title):
        program = title[:250]
    return institution, program


=======
>>>>>>> freebuff/slice-1-scholarship-verification-plan
def _infer_institution(page: FetchedPage) -> str:
    if page.is_pdf:
        return _host(page.final_url or page.url)
    if page.site_name:
        return page.site_name.strip()
    if page.title:
        for sep in (" | ", " – ", " — ", " - ", ": "):
            if sep in page.title:
                right = page.title.split(sep)[-1].strip()
                if 2 < len(right) < 80:
                    return right
        if len(page.title) < 80:
            return page.title.strip()
    return _host(page.final_url or page.url)


def _infer_program_name(page: FetchedPage) -> str:
    if page.title:
        for sep in (" | ", " – ", " — ", " - "):
            if sep in page.title:
                left = page.title.split(sep)[0].strip()
                if len(left) > 3:
                    return left
        return page.title.strip()[:250]
    return "Scholarships and funding"


def _extract_docs(sentences: list[str]) -> list[DocsAndEssayItem]:
    items: list[DocsAndEssayItem] = []
    seen: set[str] = set()
    for sentence in sentences:
        for kind, label, pattern in DOC_RULES:
            if label in seen:
                continue
            if pattern.search(sentence):
                seen.add(label)
                items.append(
                    DocsAndEssayItem(
                        item=label,
                        kind=kind,  # type: ignore[arg-type]
                        required=True,
                        evidence_snippet=sentence[:500],
                    )
                )
                if len(items) >= 12:
                    return items
    return items


def _compute_cycle_status(deadlines: list[date], today: date) -> CycleStatus:
    if not deadlines:
        return CycleStatus.UNKNOWN
    future = [d for d in deadlines if d >= today]
    if not future:
        return CycleStatus.STALE
    if (min(future) - today).days <= 30:
        return CycleStatus.CLOSING_SOON
    return CycleStatus.OPEN


def enforce_evidence(
    record: ProgramRecord, text: str
) -> tuple[ProgramRecord | None, list[str]]:
    """Drop a record whose evidence snippet is not verbatim in the fetched text."""
    if not verify_evidence(record.evidence_snippet, text):
        return None, ["Rejected: evidence_snippet is not verbatim in fetched text"]
    for item in record.docs_and_essays:
        if item.evidence_snippet and not verify_evidence(item.evidence_snippet, text):
            return None, ["Rejected: requirement evidence_snippet is not verbatim in fetched text"]
    return record, []


def extract_record(
    page: FetchedPage,
    *,
    institution_hint: str | None = None,
    program_hint: str | None = None,
    country_hint: str | None = None,
    today: date | None = None,
) -> ExtractionResult:
    """Extract one evidence-grounded ProgramRecord from a fetched page."""
    result = ExtractionResult(source_url=page.url)
    if not page.ok:
        result.reasons.append(page.error or "Page has no text")
        return result

    today = today or datetime.now(UTC).date()
    text = page.text
    sentences = _split_sentences(text)

    # Best candidate per deadline category: (date, snippet)
    candidates: dict[str, tuple[date, str]] = {}
    for sentence in sentences:
        if not DEADLINE_CUE.search(sentence):
            continue
        for date_start, _date_end, parsed in _find_dates(sentence, today):
            category = _classify_deadline(sentence, date_start)
            current = candidates.get(category)
            prefer = current is None
            if current is not None:
                cur_date = current[0]
                cur_future = cur_date >= today
                new_future = parsed >= today
                if new_future and not cur_future:
                    prefer = True
                elif new_future and cur_future:
                    prefer = parsed < cur_date
                elif not new_future and not cur_future:
                    prefer = parsed > cur_date
            if prefer:
                candidates[category] = (parsed, sentence)

    verified: dict[str, tuple[date, str]] = {}
    for category, (deadline_date, snippet) in candidates.items():
        if verify_evidence(snippet, text):
            verified[category] = (deadline_date, snippet)
        else:
            result.rejected_deadlines.append(
                f"{category}: {deadline_date.isoformat()} (evidence not found)"
            )

    if not verified:
        result.reasons.append("No evidence-grounded deadline found")
        return result

    # Primary snippet: prefer admission, then funding, then priority.
    primary_category = next(
        (c for c in ("admission", "funding", "priority") if c in verified),
        next(iter(verified)),
    )
    evidence_snippet = verified[primary_category][1][:1000]

    deadlines = [d for d, _ in verified.values()]
    cycle_status = _compute_cycle_status(deadlines, today)
    docs = _extract_docs(sentences)

    confidence = 0.40
    confidence += 0.30  # at least one verified deadline exists
    confidence += 0.10 * (len(verified) - 1)
    if docs:
        confidence += 0.05
    confidence = round(min(confidence, 0.95), 2)

    if cycle_status == CycleStatus.STALE:
        label = ConfidenceLabel.STALE
    elif confidence >= 0.60:
        label = ConfidenceLabel.HIGH
    else:
        label = ConfidenceLabel.VERIFY

    title_context = f"{page.title}\n{text[:5000]}"
<<<<<<< HEAD
    program_name = _infer_program_name(page)
    if program_hint and (page.is_pdf or is_weak_name(program_name)):
        program_name = program_hint
    institution = _infer_institution(page)
    if institution_hint and (page.is_pdf or is_weak_name(institution)):
        institution = institution_hint
    if institution.strip().lower() == program_name.strip().lower():
        # Title has no institution part (for example a bare page title).
        fallback = institution_hint or _host(page.final_url or page.url)
        if fallback and not is_weak_name(fallback):
            institution = fallback
        elif fallback:
            institution = fallback
=======
    program_name = program_hint or _infer_program_name(page)
    institution = institution_hint or _infer_institution(page)
    if not institution_hint and institution.strip().lower() == program_name.strip().lower():
        # Title has no institution part (for example a bare page title).
        institution = _host(page.final_url or page.url)
>>>>>>> freebuff/slice-1-scholarship-verification-plan
    record = ProgramRecord(
        source_url=page.url,
        canonical_url="",  # filled by caller via canonicalize_url
        institution=institution,
        program_name=program_name,
        degree=_infer_degree(title_context),
        country=country_hint or _infer_country(page.final_url or page.url),
        funding_type=_infer_funding_type(title_context),
        admission_deadline=verified["admission"][0] if "admission" in verified else None,
        funding_deadline=verified["funding"][0] if "funding" in verified else None,
        priority_deadline=verified["priority"][0] if "priority" in verified else None,
        cycle_status=cycle_status,
        docs_and_essays=docs,
        evidence_snippet=evidence_snippet,
        confidence_label=label,
        confidence_score=confidence,
        scraped_at=page.fetched_at,
        snapshot_hash=text_hash(text),
    )
    checked, reasons = enforce_evidence(record, text)
    if checked is None:
        result.reasons.extend(reasons)
        return result
    result.record = checked
    result.evidence_verified = True
    return result
