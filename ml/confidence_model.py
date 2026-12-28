"""Extraction-confidence classifier.

Wraps a scikit-learn classifier trained on real fetched pages (see
``ml/train_confidence.py``). Outputs one of ``High Confidence`` /
``Verify Manually`` / ``Stale Cycle`` plus a calibrated probability score.

Rule guard kept from the extractor: a record without verbatim evidence can
never be ``High Confidence``.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import joblib

from app.config import Settings, get_settings
from app.schemas import ConfidenceLabel, ExtractionResult, FetchedPage
from ml.confidence_features import (
    FEATURE_NAMES,
    feature_row,
    features_from_page,
    features_from_program,
)

ARTIFACT_NAME = "confidence_model.joblib"
LABELS: tuple[str, ...] = (
    ConfidenceLabel.HIGH.value,
    ConfidenceLabel.VERIFY.value,
    ConfidenceLabel.STALE.value,
)


@dataclass
class ConfidencePrediction:
    label: str
    probability: float
    model_used: bool
    top_features: list[tuple[str, float]]


def artifacts_dir(settings: Settings | None = None) -> Path:
    settings = settings or get_settings()
    path = Path(settings.ml_artifacts_dir)
    if not path.is_absolute():
        path = Path(__file__).resolve().parent.parent / path
    return path


def artifact_path(settings: Settings | None = None) -> Path:
    return artifacts_dir(settings) / ARTIFACT_NAME


def load_artifact(settings: Settings | None = None) -> dict[str, Any] | None:
    """Load the saved classifier bundle, or None when no artifact exists."""
    path = artifact_path(settings)
    if not path.exists():
        return None
    try:
        bundle = joblib.load(path)
    except Exception:
        return None
    if not isinstance(bundle, dict) or "model" not in bundle:
        return None
    return bundle


def _top_features(features: dict[str, float], limit: int = 3) -> list[tuple[str, float]]:
    ranked = sorted(features.items(), key=lambda item: abs(item[1]), reverse=True)
    return [(name, round(value, 4)) for name, value in ranked[:limit]]


def predict_from_features(
    features: dict[str, float],
    *,
    bundle: dict[str, Any] | None = None,
    settings: Settings | None = None,
) -> ConfidencePrediction:
    """Classify one feature dict. Falls back to rules when no model exists."""
    bundle = bundle if bundle is not None else load_artifact(settings)
    names = list(bundle.get("feature_names", FEATURE_NAMES)) if bundle else FEATURE_NAMES

    if features.get("evidence_verified", 0.0) < 0.5:
        probability = 0.5
        if bundle is not None:
            try:
                probs = bundle["model"].predict_proba([feature_row(features)])
                classes = list(bundle["model"].classes_)
                if ConfidenceLabel.VERIFY.value in classes:
                    probability = float(probs[0][classes.index(ConfidenceLabel.VERIFY.value)])
            except Exception:
                probability = 0.5
        return ConfidencePrediction(
            label=ConfidenceLabel.VERIFY.value,
            probability=round(probability, 4),
            model_used=bundle is not None,
            top_features=_top_features(features),
        )

    if bundle is None:
        label = _rule_label(features)
        return ConfidencePrediction(
            label=label,
            probability=0.5,
            model_used=False,
            top_features=_top_features(features),
        )

    row = [float(features.get(name, 0.0)) for name in names]
    probs = bundle["model"].predict_proba([row])[0]
    classes = list(bundle["model"].classes_)
    best_index = int(max(range(len(probs)), key=lambda i: probs[i]))
    label = str(classes[best_index])
    probability = float(probs[best_index])
    return ConfidencePrediction(
        label=label,
        probability=round(probability, 4),
        model_used=True,
        top_features=_top_features(features),
    )


def _rule_label(features: dict[str, float]) -> str:
    if features.get("deadline_in_past", 0.0) >= 0.5 and features.get("stale_keyword", 0.0) >= 0.5:
        return ConfidenceLabel.STALE.value
    if (
        features.get("evidence_verified", 0.0) >= 0.5
        and features.get("deadline_type_count", 0.0) > 0
    ):
        return ConfidenceLabel.HIGH.value
    return ConfidenceLabel.VERIFY.value


def classify_extraction(
    page: FetchedPage,
    result: ExtractionResult,
    *,
    settings: Settings | None = None,
    bundle: dict[str, Any] | None = None,
) -> ConfidencePrediction:
    """Classify one extraction using observable page + extraction signals."""
    features = features_from_page(page, result)
    return predict_from_features(features, bundle=bundle, settings=settings)


def classify_program(
    program: dict[str, Any],
    *,
    settings: Settings | None = None,
    bundle: dict[str, Any] | None = None,
) -> ConfidencePrediction:
    """Classify a stored program row using its stored evidence and deadlines."""
    features = features_from_program(program)
    return predict_from_features(features, bundle=bundle, settings=settings)
