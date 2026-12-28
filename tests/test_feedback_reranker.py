"""Feedback re-ranker tests with local label fixtures."""

from __future__ import annotations

from ml.feedback_reranker import FEATURE_KEYS, rerank


def _row(
    program_id: str,
    fit_score: float,
    status: str,
    *,
    semantic: float,
    country: float,
) -> dict[str, object]:
    breakdown = {key: 0.5 for key in FEATURE_KEYS}
    breakdown["semantic_similarity"] = semantic
    breakdown["country_match"] = country
    return {
        "program_id": program_id,
        "fit_score": fit_score,
        "user_status": status,
        "score_breakdown": breakdown,
    }


def test_rerank_moves_unreviewed_row_with_labels() -> None:
    programs = [
        _row("short_1", 0.60, "shortlist", semantic=0.9, country=1.0),
        _row("short_2", 0.55, "shortlist", semantic=0.85, country=1.0),
        _row("skip_1", 0.70, "skip", semantic=0.1, country=0.0),
        _row("skip_2", 0.65, "skip", semantic=0.15, country=0.0),
        _row("unreviewed", 0.50, "maybe", semantic=0.95, country=1.0),
    ]
    result = rerank(programs, alpha=0.5)
    assert result["fitted"] is True
    assert result["positive_count"] == 2
    assert result["negative_count"] == 2
    assert set(result["coefficients"]) == set(FEATURE_KEYS)
    assert result["rank_deltas"]["unreviewed"] >= 1
    assert result["ranks"]["unreviewed"] < result["base_ranks"]["unreviewed"]
    # Reviewed rows keep their base fit score as the adjusted score.
    assert result["adjusted_scores"]["short_1"] == 0.60
    assert result["adjusted_scores"]["skip_1"] == 0.70


def test_rerank_is_inactive_without_both_classes() -> None:
    programs = [
        _row("a", 0.8, "shortlist", semantic=0.9, country=1.0),
        _row("b", 0.7, "maybe", semantic=0.5, country=1.0),
        _row("c", 0.6, "maybe", semantic=0.4, country=0.0),
    ]
    result = rerank(programs, alpha=0.2)
    assert result["fitted"] is False
    assert result["ranks"] == result["base_ranks"]
    assert all(delta == 0 for delta in result["rank_deltas"].values())
    assert "reason" in result


def test_alpha_zero_keeps_base_rank() -> None:
    programs = [
        _row("short_1", 0.60, "shortlist", semantic=0.9, country=1.0),
        _row("short_2", 0.55, "shortlist", semantic=0.85, country=1.0),
        _row("skip_1", 0.70, "skip", semantic=0.1, country=0.0),
        _row("skip_2", 0.65, "skip", semantic=0.15, country=0.0),
        _row("unreviewed", 0.50, "maybe", semantic=0.95, country=1.0),
    ]
    result = rerank(programs, alpha=0.0)
    assert result["fitted"] is True
    assert result["ranks"] == result["base_ranks"]
    assert all(delta == 0 for delta in result["rank_deltas"].values())
