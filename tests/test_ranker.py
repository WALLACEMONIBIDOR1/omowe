"""Ranker tests: normalized features, transparent breakdown, adjustable weights."""

from __future__ import annotations

import hashlib
import re

import numpy as np

from app.config import Settings
from app.schemas import ApplicantProfile, FundingType
from ml.ranker import (
    FEATURE_KEYS,
    HybridFitRanker,
    normalize_weights,
    program_text,
)

PROFILE = ApplicantProfile(
    first_choice={"field": "Data Science", "degree": "Master's", "country": "Canada"},
    second_choice={"field": "Computer Science", "degree": "PhD / Doctoral", "country": "Germany"},
    gpa=3.8,
    gpa_scale=4.0,
    countries=["Canada"],
    funding_need=FundingType.FULL,
    waivers=["GRE waiver"],
)


def _fake_embed(texts: list[str]) -> np.ndarray:
    dims = 24
    matrix = np.zeros((len(texts), dims))
    for row, text in enumerate(texts):
        for token in re.findall(r"[a-z]+", text.lower()):
            bucket = int(hashlib.sha256(token.encode()).hexdigest(), 16) % dims
            matrix[row, bucket] += 1.0
    return matrix


def _program(
    program_id: str,
    *,
    program_name: str = "Master of Data Science",
    country: str = "Canada",
    funding_type: str = "full",
    docs: list[dict[str, str]] | None = None,
) -> dict[str, object]:
    return {
        "program_id": program_id,
        "institution": "Example University",
        "program_name": program_name,
        "degree": "Master's",
        "country": country,
        "funding_type": funding_type,
        "docs_and_essays": docs or [],
    }


def test_normalize_weights_rejects_bad_input() -> None:
    weights = normalize_weights({"semantic_similarity": 1.0, "gpa_margin": 1.0})
    assert abs(sum(weights.values()) - 1.0) < 1e-9
    zero_weights = {key: 0.0 for key in FEATURE_KEYS}
    bad_inputs = [{"unknown": 1.0}, {"gpa_margin": -1.0}, zero_weights]
    for bad in bad_inputs:
        try:
            normalize_weights(bad)
        except ValueError:
            pass
        else:
            raise AssertionError(f"expected ValueError for {bad}")


def test_score_program_breakdown_is_transparent() -> None:
    ranker = HybridFitRanker(Settings(ml_auto_rescore=False), embed_fn=_fake_embed)
    program = _program("p1")
    breakdown = ranker.score_program(PROFILE, program)
    for key in FEATURE_KEYS:
        assert 0.0 <= breakdown[key] <= 1.0
    assert abs(sum(breakdown["weights"].values()) - 1.0) < 1e-9
    expected = sum(breakdown[key] * breakdown["weights"][key] for key in FEATURE_KEYS)
    assert abs(breakdown["final_score"] - round(expected, 4)) < 1e-6
    assert "probability" not in breakdown
    assert breakdown["country_match"] == 1.0
    assert breakdown["funding_match"] == 1.0
    assert breakdown["gpa_margin"] > 0.5
    # Profile needs a GRE waiver and no test is listed in program docs.
    assert breakdown["waiver_compatibility"] == 1.0


def test_waiver_compatibility_drops_when_test_required() -> None:
    ranker = HybridFitRanker(Settings(ml_auto_rescore=False), embed_fn=_fake_embed)
    program = _program("p1", docs=[{"item": "GRE / GMAT", "kind": "test"}])
    breakdown = ranker.score_program(PROFILE, program)
    assert breakdown["waiver_compatibility"] == 0.0


def test_missing_profile_fields_are_neutral() -> None:
    empty = ApplicantProfile()
    ranker = HybridFitRanker(Settings(ml_auto_rescore=False), embed_fn=_fake_embed)
    breakdown = ranker.score_program(empty, _program("p1", country="", funding_type="unspecified"))
    assert breakdown["gpa_margin"] == 0.5
    assert breakdown["country_match"] == 0.5
    assert breakdown["choice_tier"] == 0.5


def test_weights_change_score_and_ranking() -> None:
    ranker = HybridFitRanker(Settings(ml_auto_rescore=False), embed_fn=_fake_embed)
    programs = [
        _program("canada_full", country="Canada", funding_type="full"),
        _program(
            "germany_partial",
            program_name="Master of Data Science",
            country="Germany",
            funding_type="partial",
            docs=[{"item": "GRE / GMAT", "kind": "test"}],
        ),
    ]
    semantic_weights = {key: 0.0 for key in FEATURE_KEYS}
    semantic_weights["semantic_similarity"] = 1.0
    structured_weights = {key: 0.0 for key in FEATURE_KEYS}
    structured_weights["country_match"] = 1.0
    structured_weights["funding_match"] = 1.0
    semantic_only = ranker.score_programs(PROFILE, programs, weights=semantic_weights)
    country_funding = ranker.score_programs(PROFILE, programs, weights=structured_weights)
    canada_semantic = next(r for r in semantic_only if r["program_id"] == "canada_full")
    canada_structured = next(r for r in country_funding if r["program_id"] == "canada_full")
    germany_structured = next(
        r for r in country_funding if r["program_id"] == "germany_partial"
    )
    assert canada_structured["fit_score"] > germany_structured["fit_score"]
    assert canada_semantic["breakdown"]["weights"]["semantic_similarity"] == 1.0
    assert len({r["rank_position"] for r in country_funding}) == 2
    assert "Data Science" in program_text(programs[0])
