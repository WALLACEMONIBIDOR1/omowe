"""ML service layer: ties ranker, deadline risk forecaster and feedback re-ranker to the DB.

Only ML-owned workspace fields are written: fit_score, score_breakdown_json,
risk_tier, recommended_start_date and rank_position. Manual overrides,
user_status and scraped deadlines are never touched.
"""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from typing import Any

from app.config import Settings, get_settings
from app.schemas import ApplicantProfile
from db.repository import Repository
from ml.clustering import forecast_programs
from ml.confidence_features import feature_row  # noqa: F401 - re-exported for callers
from ml.confidence_model import (
    ConfidencePrediction,
    artifact_path,
    classify_program,
    load_artifact,
)
from ml.feedback_reranker import DEFAULT_ALPHA, rerank
from ml.ranker import DEFAULT_WEIGHTS, HybridFitRanker, normalize_weights
from ml.train_confidence import METRICS_NAME, metrics_path


class MLServiceError(RuntimeError):
    pass


class MLService:
    def __init__(
        self,
        repo: Repository,
        *,
        settings: Settings | None = None,
        ranker: HybridFitRanker | None = None,
    ) -> None:
        self.repo = repo
        self.settings = settings or get_settings()
        self.ranker = ranker or HybridFitRanker(self.settings)

    def rescore_workspace(
        self,
        workspace_id: str,
        *,
        weights: dict[str, float] | None = None,
        feedback_alpha: float | None = None,
        today: date | None = None,
    ) -> dict[str, Any]:
        """Recompute fit, risk, ranks and feedback deltas for one workspace."""
        today = today or datetime.now(UTC).date()
        used_weights = normalize_weights(weights)
        alpha = DEFAULT_ALPHA if feedback_alpha is None else float(feedback_alpha)
        if not 0.0 <= alpha <= 1.0:
            raise ValueError("feedback_alpha must be between 0 and 1")

        profile_row = self.repo.get_latest_profile(workspace_id)
        if profile_row is None:
            raise MLServiceError("No applicant profile. Finish the profiler chat first.")
        profile = ApplicantProfile.model_validate(profile_row.structured_json or {})
        programs = self.repo.list_workspace_programs(workspace_id)
        if not programs:
            return {
                "workspace_id": workspace_id,
                "scored": 0,
                "weights": used_weights,
                "feedback": {"fitted": False, "alpha": alpha, "labeled_count": 0},
                "risk_counts": {},
                "weeks": [],
                "bottleneck_weeks": [],
            }

        scored_rows = self.ranker.score_programs(profile, programs, weights=used_weights)
        scored_by_id = {row["program_id"]: row for row in scored_rows}
        forecast = forecast_programs(programs, today=today)

        rerank_input: list[dict[str, Any]] = []
        for program in programs:
            program_id = str(program["program_id"])
            scored = scored_by_id[program_id]
            rerank_input.append(
                {
                    "program_id": program_id,
                    "fit_score": scored["fit_score"],
                    "score_breakdown": scored["breakdown"],
                    "user_status": program.get("user_status"),
                }
            )
        feedback = rerank(
            rerank_input, alpha=alpha, min_per_class=self.settings.ml_reranker_min_labels
        )
        ranks = feedback["ranks"]
        base_ranks = feedback["base_ranks"]
        deltas = feedback["rank_deltas"]

        risk_counts: dict[str, int] = {}
        for program in programs:
            program_id = str(program["program_id"])
            scored = scored_by_id[program_id]
            program_forecast = forecast["programs"][program_id]
            risk_tier = str(program_forecast["risk_tier"])
            risk_counts[risk_tier] = risk_counts.get(risk_tier, 0) + 1
            breakdown = dict(scored["breakdown"])
            breakdown.update(
                {
                    "risk_tier": risk_tier,
                    "risk_reason": program_forecast["reason"],
                    "effort_score": program_forecast["effort_score"],
                    "lead_days": program_forecast["lead_days"],
                    "earliest_deadline": (
                        program_forecast["earliest_deadline"].isoformat()
                        if program_forecast["earliest_deadline"]
                        else None
                    ),
                    "deadline_type": program_forecast["deadline_type"],
                    "bottleneck_week": program_forecast["bottleneck_week"],
                    "base_fit_score": scored["fit_score"],
                    "base_rank": base_ranks[program_id],
                    "rank_delta": deltas.get(program_id, 0),
                    "feedback_rank": ranks[program_id],
                    "feedback_fitted": feedback["fitted"],
                    "preference_score": (
                        feedback.get("preference_scores", {}).get(program_id)
                        if feedback["fitted"]
                        else None
                    ),
                    "feedback_adjusted_score": (
                        feedback.get("adjusted_scores", {}).get(program_id)
                        if feedback["fitted"]
                        else scored["fit_score"]
                    ),
                    "weights": used_weights,
                }
            )
            self.repo.update_workspace_program_ml(
                workspace_id,
                program_id,
                fit_score=scored["fit_score"],
                score_breakdown=breakdown,
                risk_tier=risk_tier,
                recommended_start_date=program_forecast["recommended_start_date"],
                rank_position=int(ranks[program_id]),
            )

        return {
            "workspace_id": workspace_id,
            "scored": len(programs),
            "today": today.isoformat(),
            "weights": used_weights,
            "feedback": {
                "fitted": feedback["fitted"],
                "alpha": feedback["alpha"],
                "labeled_count": feedback["labeled_count"],
                "positive_count": feedback["positive_count"],
                "negative_count": feedback["negative_count"],
                "coefficients": feedback["coefficients"],
                "reason": feedback.get("reason"),
            },
            "risk_counts": risk_counts,
            "weeks": forecast["weeks"],
            "bottleneck_weeks": forecast["bottleneck_weeks"],
        }

    def summary(self, workspace_id: str) -> dict[str, Any]:
        """Current risk stats, bottleneck weeks and weights for one workspace."""
        programs = self.repo.list_workspace_programs(workspace_id)
        forecast = forecast_programs(programs)
        risk_counts: dict[str, int] = {}
        last_weights: dict[str, float] | None = None
        for program in programs:
            tier = program.get("risk_tier")
            if tier:
                risk_counts[str(tier)] = risk_counts.get(str(tier), 0) + 1
            if last_weights is None:
                breakdown = program.get("score_breakdown") or {}
                if isinstance(breakdown.get("weights"), dict) and breakdown["weights"]:
                    last_weights = breakdown["weights"]
        return {
            "workspace_id": workspace_id,
            "default_weights": normalize_weights(None),
            "weights": last_weights or normalize_weights(None),
            "risk_counts": risk_counts,
            "today": forecast["today"],
            "weeks": forecast["weeks"],
            "bottleneck_weeks": forecast["bottleneck_weeks"],
            "program_count": len(programs),
            "confidence_model_available": artifact_path(self.settings).exists(),
        }

    def rescore_confidence(self, workspace_id: str) -> dict[str, Any]:
        """Re-classify extraction confidence for programs in this workspace.

        Uses observable stored signals. Never changes deadlines or evidence.
        """
        bundle = load_artifact(self.settings)
        programs = self.repo.list_workspace_programs(workspace_id)
        updated: list[dict[str, Any]] = []
        for program in programs:
            prediction: ConfidencePrediction = classify_program(
                program, settings=self.settings, bundle=bundle
            )
            self.repo.update_program_confidence(
                str(program["program_id"]),
                label=prediction.label,
                score=prediction.probability,
            )
            updated.append(
                {
                    "program_id": program["program_id"],
                    "confidence_label": prediction.label,
                    "confidence_score": prediction.probability,
                    "model_used": prediction.model_used,
                }
            )
        return {"updated": len(updated), "programs": updated}

    def evaluation(self) -> dict[str, Any]:
        """Return stored CV metrics and artifact status for the ML Evaluation tab."""
        path = metrics_path(self.settings)
        metrics: dict[str, Any] | None = None
        if path.exists():
            try:
                metrics = json.loads(path.read_text(encoding="utf-8"))
            except json.JSONDecodeError:
                metrics = None
        return {
            "metrics": metrics,
            "metrics_path": str(path),
            "artifact_available": artifact_path(self.settings).exists(),
            "default_weights": normalize_weights(None),
            "default_weights_raw": dict(DEFAULT_WEIGHTS),
            "default_feedback_alpha": DEFAULT_ALPHA,
            "metrics_file": METRICS_NAME,
            "confidence_classes": ["High Confidence", "Verify Manually", "Stale Cycle"],
        }
