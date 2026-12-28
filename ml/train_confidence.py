"""Reproducible training + stratified CV for the extraction-confidence classifier.

Dataset: JSONL rows from ``scripts/collect_confidence_data.py`` (real fetched
pages labeled by the evidence-grounded extractor outcome).

Usage:
    python -m ml.train_confidence
    python -m ml.train_confidence --data ml/artifacts/confidence_training_data.jsonl
"""

from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import joblib
import numpy as np
from sklearn.ensemble import HistGradientBoostingClassifier
from sklearn.inspection import permutation_importance
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    accuracy_score,
    confusion_matrix,
    precision_recall_fscore_support,
)
from sklearn.model_selection import StratifiedKFold, cross_val_predict

from app.config import Settings, get_settings
from ml.confidence_features import FEATURE_NAMES, feature_row
from ml.confidence_model import ARTIFACT_NAME, LABELS, artifacts_dir

DATASET_NAME = "confidence_training_data.jsonl"
METRICS_NAME = "confidence_metrics.json"
RANDOM_STATE = 42


class TrainingDataError(ValueError):
    pass


def dataset_path(settings: Settings | None = None) -> Path:
    return artifacts_dir(settings) / DATASET_NAME


def metrics_path(settings: Settings | None = None) -> Path:
    return artifacts_dir(settings) / METRICS_NAME


def load_dataset(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        raise TrainingDataError(f"Dataset not found: {path}")
    rows: list[dict[str, Any]] = []
    for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise TrainingDataError(f"Invalid JSON on line {line_number}") from exc
        if row.get("label") not in LABELS:
            raise TrainingDataError(f"Unknown label on line {line_number}: {row.get('label')!r}")
        features = row.get("features")
        if not isinstance(features, dict) or not features:
            raise TrainingDataError(f"Missing features on line {line_number}")
        rows.append(row)
    if not rows:
        raise TrainingDataError(f"Dataset is empty: {path}")
    return rows


def build_matrices(rows: list[dict[str, Any]]) -> tuple[np.ndarray, np.ndarray]:
    x = np.array([feature_row(row["features"]) for row in rows], dtype=float)
    y = np.array([row["label"] for row in rows], dtype=object)
    return x, y


def candidate_models() -> dict[str, Any]:
    return {
        "logistic_regression": LogisticRegression(
            max_iter=3000, random_state=RANDOM_STATE
        ),
        "hist_gradient_boosting": HistGradientBoostingClassifier(
            random_state=RANDOM_STATE,
            max_depth=2,
            learning_rate=0.1,
            max_iter=80,
            min_samples_leaf=1,
        ),
    }


def _metrics_dict(y_true: np.ndarray, y_pred: np.ndarray) -> dict[str, Any]:
    present_labels = [label for label in LABELS if label in set(y_true) | set(y_pred)]
    precision, recall, f1, support = precision_recall_fscore_support(
        y_true, y_pred, labels=present_labels, average=None, zero_division=0
    )
    per_class = {
        label: {
            "precision": round(float(precision[i]), 4),
            "recall": round(float(recall[i]), 4),
            "f1": round(float(f1[i]), 4),
            "support": int(support[i]),
        }
        for i, label in enumerate(present_labels)
    }
    macro_p, macro_r, macro_f1, _ = precision_recall_fscore_support(
        y_true, y_pred, labels=present_labels, average="macro", zero_division=0
    )
    weighted_p, weighted_r, weighted_f1, _ = precision_recall_fscore_support(
        y_true, y_pred, labels=present_labels, average="weighted", zero_division=0
    )
    matrix = confusion_matrix(y_true, y_pred, labels=list(LABELS)).tolist()
    return {
        "accuracy": round(float(accuracy_score(y_true, y_pred)), 4),
        "macro_precision": round(float(macro_p), 4),
        "macro_recall": round(float(macro_r), 4),
        "macro_f1": round(float(macro_f1), 4),
        "weighted_precision": round(float(weighted_p), 4),
        "weighted_recall": round(float(weighted_r), 4),
        "weighted_f1": round(float(weighted_f1), 4),
        "per_class": per_class,
        "confusion_matrix": matrix,
        "labels": list(LABELS),
    }


def _feature_importance(
    model: Any, model_name: str, x: np.ndarray, y: np.ndarray
) -> tuple[dict[str, float], str]:
    if model_name == "logistic_regression" and hasattr(model, "coef_"):
        raw = np.mean(np.abs(model.coef_), axis=0)
        method = "mean_abs_coefficient"
    else:
        result = permutation_importance(
            model, x, y, n_repeats=10, random_state=RANDOM_STATE, scoring="f1_macro"
        )
        raw = np.maximum(np.asarray(result.importances_mean, dtype=float), 0.0)
        method = "permutation_importance_f1_macro"
    total = float(raw.sum())
    values = raw / total if total > 0 else raw
    return (
        {name: round(float(value), 4) for name, value in zip(FEATURE_NAMES, values, strict=True)},
        method,
    )


def run_training(
    *,
    data_path: Path | None = None,
    artifacts_path: Path | None = None,
    settings: Settings | None = None,
    min_samples: int | None = None,
    save: bool = True,
) -> dict[str, Any]:
    """Run stratified CV, pick the best model, save artifact + metrics JSON."""
    settings = settings or get_settings()
    data_path = data_path or dataset_path(settings)
    artifacts_path = artifacts_path or artifacts_dir(settings)
    min_samples = min_samples if min_samples is not None else settings.ml_confidence_min_samples

    rows = load_dataset(data_path)
    x, y = build_matrices(rows)
    label_counts = {label: int(sum(1 for value in y if value == label)) for label in LABELS}
    present = [label for label, count in label_counts.items() if count > 0]
    min_count = min(label_counts[label] for label in present)
    if len(rows) < min_samples:
        raise TrainingDataError(
            f"Need at least {min_samples} real labeled samples, found {len(rows)}"
        )
    if len(present) < 2:
        raise TrainingDataError("Need at least two confidence classes to train a classifier")
    if min_count < 2:
        raise TrainingDataError(
            f"Need at least 2 samples per class for stratified CV; counts: {label_counts}"
        )

    n_splits = min(5, min_count)
    cv = StratifiedKFold(n_splits=n_splits, shuffle=True, random_state=RANDOM_STATE)
    model_results: dict[str, Any] = {}
    fitted_models: dict[str, Any] = {}
    for name, model in candidate_models().items():
        predictions = cross_val_predict(model, x, y, cv=cv, method="predict")
        model_results[name] = _metrics_dict(y, predictions)
        fitted_models[name] = model.fit(x, y)

    best_name = max(
        model_results,
        key=lambda name: (
            model_results[name]["macro_f1"],
            model_results[name]["accuracy"],
            1 if name == "logistic_regression" else 0,
        ),
    )
    # Prefer the linear model when it is within 0.02 macro F1: its probabilities
    # are more stable on small real datasets.
    if (
        best_name != "logistic_regression"
        and "logistic_regression" in model_results
        and model_results["logistic_regression"]["macro_f1"]
        >= model_results[best_name]["macro_f1"] - 0.02
    ):
        best_name = "logistic_regression"
    best_model = fitted_models[best_name]
    importance, importance_method = _feature_importance(best_model, best_name, x, y)
    generated_at = datetime.now(UTC).isoformat()
    metrics: dict[str, Any] = {
        "generated_at": generated_at,
        "dataset_path": str(data_path),
        "samples": len(rows),
        "label_counts": label_counts,
        "cv_folds": n_splits,
        "cv_strategy": "StratifiedKFold(shuffle=True, random_state=42)",
        "selected_model": best_name,
        "models": model_results,
        "confusion_matrix": model_results[best_name]["confusion_matrix"],
        "labels": list(LABELS),
        "feature_importance": importance,
        "feature_importance_method": importance_method,
    }

    if save:
        artifacts_path.mkdir(parents=True, exist_ok=True)
        bundle = {
            "model": best_model,
            "model_type": best_name,
            "feature_names": list(FEATURE_NAMES),
            "classes": [str(label) for label in best_model.classes_],
            "metrics": metrics,
        }
        joblib.dump(bundle, artifacts_path / ARTIFACT_NAME)
        (artifacts_path / METRICS_NAME).write_text(
            json.dumps(metrics, indent=2), encoding="utf-8"
        )
    return metrics


def main() -> None:
    parser = argparse.ArgumentParser(description="Train the extraction-confidence classifier")
    parser.add_argument("--data", type=Path, default=None, help="Path to the JSONL dataset")
    parser.add_argument("--artifacts-dir", type=Path, default=None, help="Directory for artifacts")
    parser.add_argument("--min-samples", type=int, default=None, help="Minimum samples required")
    parser.add_argument("--no-save", action="store_true", help="Cross-validate without saving")
    args = parser.parse_args()

    metrics = run_training(
        data_path=args.data,
        artifacts_path=args.artifacts_dir,
        min_samples=args.min_samples,
        save=not args.no_save,
    )
    print(f"Samples: {metrics['samples']} {metrics['label_counts']}")
    print(f"CV folds: {metrics['cv_folds']} | selected: {metrics['selected_model']}")
    for name, result in metrics["models"].items():
        print(
            f"- {name}: accuracy={result['accuracy']} macro_f1={result['macro_f1']} "
            f"macro_precision={result['macro_precision']} macro_recall={result['macro_recall']}"
        )
        for label, values in result["per_class"].items():
            print(
                f"    {label}: P={values['precision']} R={values['recall']} "
                f"F1={values['f1']} support={values['support']}"
            )
    print("Confusion matrix (rows=true, cols=pred):", metrics["labels"])
    for label, row in zip(metrics["labels"], metrics["confusion_matrix"], strict=True):
        print(f"  {label}: {row}")
    print(f"Feature importance ({metrics['feature_importance_method']}):")
    for name, value in metrics["feature_importance"].items():
        print(f"  {name}: {value}")


if __name__ == "__main__":
    main()
