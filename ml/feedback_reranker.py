"""Online preference re-ranker fitted on Shortlist / Maybe / Skip user labels.

Labels:
- shortlist, applied, submitted -> 1.0
- skip -> 0.0
- maybe (the default status) and other statuses are neutral / unreviewed.

A regularized Ridge model is fitted on the ranker's structured features.
Reviewed rows keep their base fit score; unreviewed rows get
``base_fit + alpha * (preference_score - 0.5)``. The rank delta is
``base_rank - new_rank`` (positive means the row moved up).
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np

from app.schemas import UserStatus

POSITIVE_STATUSES: frozenset[str] = frozenset(
    {UserStatus.SHORTLIST.value, UserStatus.APPLIED.value, UserStatus.SUBMITTED.value}
)
NEGATIVE_STATUSES: frozenset[str] = frozenset({UserStatus.SKIP.value})
FEATURE_KEYS: tuple[str, ...] = (
    "semantic_similarity",
    "gpa_margin",
    "funding_match",
    "country_match",
    "waiver_compatibility",
    "choice_tier",
)
DEFAULT_ALPHA = 0.2
DEFAULT_MIN_PER_CLASS = 2
RIDGE_ALPHA = 1.0


def _feature_vector(program: dict[str, Any]) -> list[float]:
    breakdown = program.get("score_breakdown") or program.get("score_breakdown_json") or {}
    return [float(breakdown.get(key, 0.0) or 0.0) for key in FEATURE_KEYS]


def _base_rank(programs: Sequence[dict[str, Any]]) -> dict[str, int]:
    ordered = sorted(
        programs,
        key=lambda p: (
            -float(p.get("fit_score") if p.get("fit_score") is not None else 0.0),
            str(p.get("program_id") or ""),
        ),
    )
    return {str(row.get("program_id") or ""): index for index, row in enumerate(ordered, start=1)}


def rerank(
    programs: Sequence[dict[str, Any]],
    *,
    alpha: float = DEFAULT_ALPHA,
    min_per_class: int = DEFAULT_MIN_PER_CLASS,
) -> dict[str, Any]:
    """Re-rank rows using explicit user labels. Returns scores, ranks and deltas."""
    rows = [dict(program) for program in programs]
    base_ranks = _base_rank(rows)
    alpha = float(min(max(alpha, 0.0), 1.0))
    labeled: list[int] = []
    targets: list[float] = []
    for index, row in enumerate(rows):
        status = str(row.get("user_status") or "").lower()
        if status in POSITIVE_STATUSES:
            labeled.append(index)
            targets.append(1.0)
        elif status in NEGATIVE_STATUSES:
            labeled.append(index)
            targets.append(0.0)

    positive_count = sum(1 for value in targets if value == 1.0)
    negative_count = len(targets) - positive_count
    result: dict[str, Any] = {
        "fitted": False,
        "alpha": alpha,
        "labeled_count": len(labeled),
        "positive_count": positive_count,
        "negative_count": negative_count,
        "coefficients": {},
        "rank_deltas": {row_id: 0 for row_id in base_ranks},
        "base_ranks": base_ranks,
        "ranks": dict(base_ranks),
    }
    if positive_count < min_per_class or negative_count < min_per_class:
        result["reason"] = (
            f"Need at least {min_per_class} positive and {min_per_class} negative labels "
            f"(have {positive_count} positive, {negative_count} negative)"
        )
        return result

    from sklearn.linear_model import Ridge

    x_labeled = np.array([_feature_vector(rows[i]) for i in labeled], dtype=float)
    y_labeled = np.array(targets, dtype=float)
    model = Ridge(alpha=RIDGE_ALPHA)
    model.fit(x_labeled, y_labeled)
    coefficients = {
        key: round(float(coef), 4)
        for key, coef in zip(FEATURE_KEYS, model.coef_, strict=True)
    }
    preference_by_id: dict[str, float] = {}
    adjusted: dict[str, float] = {}
    labeled_ids = {str(rows[i].get("program_id") or "") for i in labeled}
    x_all = np.array([_feature_vector(row) for row in rows], dtype=float)
    predictions = np.clip(model.predict(x_all), 0.0, 1.0)
    for row, prediction in zip(rows, predictions, strict=True):
        row_id = str(row.get("program_id") or "")
        base_fit = float(row.get("fit_score") if row.get("fit_score") is not None else 0.0)
        pref = float(prediction)
        preference_by_id[row_id] = round(pref, 4)
        if row_id in labeled_ids:
            adjusted[row_id] = base_fit
        else:
            adjusted[row_id] = round(base_fit + alpha * (pref - 0.5), 4)

    ordered = sorted(
        (str(row.get("program_id") or "") for row in rows),
        key=lambda row_id: (-adjusted[row_id], row_id),
    )
    new_ranks = {row_id: index for index, row_id in enumerate(ordered, start=1)}
    rank_deltas = {row_id: base_ranks[row_id] - new_ranks[row_id] for row_id in new_ranks}
    result.update(
        {
            "fitted": True,
            "coefficients": coefficients,
            "preference_scores": preference_by_id,
            "adjusted_scores": adjusted,
            "ranks": new_ranks,
            "rank_deltas": rank_deltas,
        }
    )
    return result
