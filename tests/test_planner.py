"""Planner tests: tier priority, countries, funding, official domains, dedupe."""

from __future__ import annotations

from agent.planner import plan_queries
from app.config import Settings
from app.schemas import ApplicantProfile, FundingType


def _settings(max_results: int = 8) -> Settings:
    return Settings(pipeline_search_results_per_query=max_results)


def test_queries_favor_official_domains_and_order_by_tier() -> None:
    profile = ApplicantProfile(
        first_choice={"field": "Public Health", "degree": "Master's", "country": "United Kingdom"},
        second_choice={"field": "Epidemiology", "degree": "PhD", "country": "Germany"},
        funding_need=FundingType.FULL,
        target_min=10,
        target_max=12,
    )
    queries = plan_queries(profile, settings=_settings())
    assert queries
    assert all(q.query.lower() == q.query.lower().strip() for q in queries)
    # Priorities must be non-increasing.
    assert [q.priority for q in queries] == sorted((q.priority for q in queries), reverse=True)
    # First tier comes before second tier.
    first_positions = [i for i, q in enumerate(queries) if q.tier == 1]
    second_positions = [i for i, q in enumerate(queries) if q.tier == 2]
    assert min(first_positions) < min(second_positions)
    # Official domains: .ac.uk / gov.uk for the UK, .de for Germany.
    combined = "\n".join(q.query for q in queries)
    assert "site:.ac.uk" in combined
    assert "site:.gov.uk" in combined
    assert "fully funded" in combined
    # At least one official foundation site.
    assert any(q.source_kind == "foundation" and q.domain_hint for q in queries)
    # No duplicate query strings.
    texts = [q.query.lower() for q in queries]
    assert len(texts) == len(set(texts))


def test_country_aliases_and_foundation_matching() -> None:
    profile = ApplicantProfile(
        first_choice={"field": "Engineering", "degree": "PhD"},
        countries=["USA"],
        funding_need=FundingType.FULL,
        target_max=10,
    )
    queries = plan_queries(profile, settings=_settings())
    combined = "\n".join(q.query for q in queries)
    assert "site:.edu" in combined
    assert "site:.gov" in combined
    assert "chevening.org" not in combined  # UK-only foundation must not be added
    assert "foreign.fulbrightonline.org" in combined
    assert "mastercardfdn.org" in combined  # global foundation added once
    global_hits = [q for q in queries if "mastercardfdn.org" in q.query]
    assert len(global_hits) == 1


def test_max_queries_cap_and_unrestricted_profile_still_plans() -> None:
    profile = ApplicantProfile(funding_need=FundingType.PARTIAL, target_max=150)
    queries = plan_queries(profile, settings=_settings(), max_queries=5)
    assert 0 < len(queries) <= 5

    no_country = plan_queries(ApplicantProfile(funding_need=FundingType.PARTIAL))
    assert no_country
    assert any("site:.edu" in q.query for q in no_country)
    assert any(q.source_kind == "general" for q in no_country)


def test_max_results_flows_from_settings() -> None:
    profile = ApplicantProfile(
        first_choice={"field": "Economics", "degree": "Master's", "country": "Canada"},
        funding_need=FundingType.SELF,
    )
    queries = plan_queries(profile, settings=_settings(max_results=4))
    assert queries
    assert all(q.max_results == 4 for q in queries)
