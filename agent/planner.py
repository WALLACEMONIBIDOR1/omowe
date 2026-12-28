"""Query planner: expand an ApplicantProfile into prioritized search queries.

Queries lean toward official sources: university domains (.edu, .ac.*),
government domains (.gov, .gov.*, gc.ca, go.jp, ...) and official scholarship
foundations.
"""

from __future__ import annotations

from app.config import Settings, get_settings
from app.schemas import ApplicantProfile, ChoiceTier, FundingType, PlannedQuery

# Country (lowercase) -> (academic domain suffixes, government domain suffixes).
COUNTRY_DOMAINS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    "united states": (("edu",), ("gov",)),
    "united kingdom": (("ac.uk", "edu.uk"), ("gov.uk",)),
    "australia": (("edu.au",), ("gov.au",)),
    "new zealand": (("ac.nz",), ("govt.nz",)),
    "ireland": (("ac.ie", "ie"), ("gov.ie",)),
    "canada": (("edu.ca", "ca"), ("gc.ca",)),
    "japan": (("ac.jp",), ("go.jp",)),
    "singapore": (("edu.sg",), ("gov.sg",)),
    "hong kong": (("edu.hk",), ("gov.hk",)),
    "south africa": (("ac.za",), ("gov.za",)),
    "india": (("ac.in", "edu.in"), ("gov.in",)),
    "germany": (("de",), ("de",)),
    "netherlands": (("nl",), ("nl",)),
    "france": (("fr",), ("fr",)),
    "switzerland": (("ch",), ("ch",)),
    "sweden": (("se",), ("se",)),
    "denmark": (("dk",), ("dk",)),
    "norway": (("no",), ("no",)),
    "finland": (("fi",), ("fi",)),
}

COUNTRY_ALIASES: dict[str, str] = {
    "us": "united states",
    "usa": "united states",
    "u.s.": "united states",
    "u.s.a.": "united states",
    "america": "united states",
    "uk": "united kingdom",
    "u.k.": "united kingdom",
    "britain": "united kingdom",
    "great britain": "united kingdom",
    "england": "united kingdom",
    "scotland": "united kingdom",
}

# Official scholarship foundations: (name, domain, eligible country or None for global).
FOUNDATIONS: tuple[tuple[str, str, str | None], ...] = (
    ("Mastercard Foundation Scholars Program", "mastercardfdn.org", None),
    ("Erasmus Mundus Scholarship", "erasmus-plus.ec.europa.eu", None),
    ("Chevening Scholarship", "chevening.org", "united kingdom"),
    ("Fulbright Program", "foreign.fulbrightonline.org", "united states"),
    ("DAAD Scholarship", "daad.de", "germany"),
    ("Commonwealth Scholarship", "cscuk.fcdo.gov.uk", "united kingdom"),
    ("Gates Cambridge Scholarship", "gatescambridge.org", "united kingdom"),
    ("Rhodes Scholarship", "rhodeshouse.ox.ac.uk", "united kingdom"),
    ("Knight-Hennessy Scholars", "knighthennessy.stanford.edu", "united states"),
    ("Australia Awards", "australiaawards.gov.au", "australia"),
    ("Vanier Canada Graduate Scholarship", "vanier.gc.ca", "canada"),
    ("MEXT Scholarship", "studyinjapan.go.jp", "japan"),
)

FUNDING_KEYWORDS: dict[FundingType, str] = {
    FundingType.FULL: "fully funded",
    FundingType.PARTIAL: "partial funding",
    FundingType.SELF: "tuition fees",
    FundingType.UNSPECIFIED: "scholarship",
}

TIER_WEIGHTS = {1: 30.0, 2: 20.0, 3: 10.0}
KIND_WEIGHTS = {"university": 3.0, "government": 2.0, "foundation": 1.0, "general": 0.5}
GENERIC_ACADEMIC_SUFFIXES = ("edu", "ac.uk")


def normalize_country(country: str) -> str:
    lowered = " ".join(country.strip().lower().split())
    return COUNTRY_ALIASES.get(lowered, lowered)


def _tier_choices(profile: ApplicantProfile) -> list[tuple[int, ChoiceTier]]:
    tiers: list[tuple[int, ChoiceTier]] = []
    for tier, choice in (
        (1, profile.first_choice),
        (2, profile.second_choice),
        (3, profile.third_choice),
    ):
        if choice is not None and (choice.field.strip() or choice.degree.strip()):
            tiers.append((tier, choice))
    if tiers:
        return tiers
    # Fallback: use free-text choices as a single first-choice tier.
    field = profile.choices[0] if profile.choices else ""
    if field.strip() or profile.countries:
        tiers.append((1, ChoiceTier(field=field)))
    else:
        tiers.append((1, ChoiceTier(field="graduate")))
    return tiers


def _tier_countries(choice: ChoiceTier, profile: ApplicantProfile) -> list[str]:
    countries: list[str] = []
    if choice.country.strip():
        countries.append(choice.country.strip())
    for country in profile.countries:
        if country.strip():
            countries.append(country.strip())
    seen: set[str] = set()
    unique: list[str] = []
    for country in countries:
        key = normalize_country(country)
        if key not in seen:
            seen.add(key)
            unique.append(country)
    return unique


def _plan_for_country(
    *,
    tier: int,
    choice: ChoiceTier,
    country: str,
    funding: FundingType,
    max_results: int,
) -> list[PlannedQuery]:
    field = choice.field.strip() or "graduate"
    degree = choice.degree.strip() or "graduate"
    funding_kw = FUNDING_KEYWORDS[funding]
    normalized = normalize_country(country) if country else ""
    academic, government = COUNTRY_DOMAINS.get(normalized, ((), ()))
    country_term = f" {country.strip()}" if country.strip() else ""
    queries: list[PlannedQuery] = []

    def add(query: str, kind: str, domain_hint: str) -> None:
        queries.append(
            PlannedQuery(
                query=" ".join(query.split()),
                tier=tier,
                field=field,
                degree=degree,
                country=country.strip(),
                funding=funding,
                domain_hint=domain_hint,
                source_kind=kind,  # type: ignore[arg-type]
                priority=TIER_WEIGHTS[tier] + KIND_WEIGHTS[kind],
                max_results=max_results,
            )
        )

    if academic:
        for suffix in academic[:2]:
            add(
                f"{field} {degree} {funding_kw} scholarship{country_term} site:.{suffix}",
                "university",
                f".{suffix}",
            )
    else:
        for suffix in GENERIC_ACADEMIC_SUFFIXES:
            add(
                f"{field} {degree} {funding_kw} scholarship{country_term} site:.{suffix}",
                "university",
                f".{suffix}",
            )
        add(
            f"{field} {degree} {funding_kw} scholarship{country_term} official university",
            "general",
            "",
        )

    for suffix in government[:1]:
        add(
            f"{field} {degree} {funding_kw} scholarship{country_term} site:.{suffix}",
            "government",
            f".{suffix}",
        )

    for name, domain, eligible in FOUNDATIONS:
        if eligible is not None and normalized == eligible:
            add(f"{name} {field} {degree}{country_term} site:{domain}", "foundation", domain)

    return queries


def _plan_global_foundations(
    *, tier: int, choice: ChoiceTier, funding: FundingType, max_results: int
) -> list[PlannedQuery]:
    field = choice.field.strip() or "graduate"
    degree = choice.degree.strip() or "graduate"
    queries: list[PlannedQuery] = []
    for name, domain, eligible in FOUNDATIONS:
        if eligible is not None:
            continue
        queries.append(
            PlannedQuery(
                query=" ".join(f"{name} {field} {degree} site:{domain}".split()),
                tier=tier,
                field=field,
                degree=degree,
                funding=funding,
                domain_hint=domain,
                source_kind="foundation",
                priority=TIER_WEIGHTS[tier] + KIND_WEIGHTS["foundation"],
                max_results=max_results,
            )
        )
    return queries


def plan_queries(
    profile: ApplicantProfile,
    *,
    settings: Settings | None = None,
    max_queries: int | None = None,
) -> list[PlannedQuery]:
    """Expand the profile into a prioritized, deduplicated list of search queries."""
    settings = settings or get_settings()
    max_results = settings.pipeline_search_results_per_query
    if max_queries is None:
        max_queries = max(6, min(profile.target_max * 2, 30))

    planned: list[PlannedQuery] = []
    for tier, choice in _tier_choices(profile):
        countries = _tier_countries(choice, profile)
        if not countries:
            countries = [""]
        for country in countries:
            planned.extend(
                _plan_for_country(
                    tier=tier,
                    choice=choice,
                    country=country,
                    funding=profile.funding_need,
                    max_results=max_results,
                )
            )
        planned.extend(
            _plan_global_foundations(
                tier=tier,
                choice=choice,
                funding=profile.funding_need,
                max_results=max_results,
            )
        )

    deduped: dict[str, PlannedQuery] = {}
    for query in sorted(planned, key=lambda q: (-q.priority, q.query)):
        key = " ".join(query.query.lower().split())
        if key not in deduped:
            deduped[key] = query
    ordered = sorted(deduped.values(), key=lambda q: (-q.priority, q.query))
    return ordered[:max_queries]
