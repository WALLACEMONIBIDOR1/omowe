"""Confidence classifier tests: features, guard rule, CV training with local fixture."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime
from pathlib import Path

import pytest

from app.config import Settings
from app.schemas import (
    ConfidenceLabel,
    DocsAndEssayItem,
    ExtractionResult,
    FetchedPage,
    FundingType,
    ProgramRecord,
)
from ml.confidence_features import (
    FEATURE_NAMES,
    features_from_page,
    features_from_program,
)
from ml.confidence_model import predict_from_features
from ml.train_confidence import TrainingDataError, load_dataset, run_training


def _page(url: str, text: str, *, is_pdf: bool = False) -> FetchedPage:
    return FetchedPage(
        url=url,
        final_url=url,
        status_code=200,
        content_type="application/pdf" if is_pdf else "text/html",
        is_pdf=is_pdf,
        title="Scholarships | Example University",
        text=text,
    )


def _record(url: str, deadline: date) -> ProgramRecord:
    return ProgramRecord(
        source_url=url,
        canonical_url=url,
        institution="Example University",
        program_name="Graduate Scholarship",
        degree="Master's",
        country="United States",
        funding_type=FundingType.FULL,
        admission_deadline=deadline,
        evidence_snippet="Admission deadline: January 15, 2027.",
        docs_and_essays=[
            DocsAndEssayItem(item="Transcripts", kind="document", required=True)
        ],
        confidence_label=ConfidenceLabel.HIGH,
        confidence_score=0.7,
        scraped_at=datetime(2026, 6, 1, tzinfo=UTC),
    )


def test_features_from_page_cover_all_names() -> None:
    url = "https://example.edu/scholarships"
    page = _page(url, "Admission deadline: January 15, 2027. Applications close soon.")
    record = _record(url, date(2027, 1, 15))
    result = ExtractionResult(
        source_url=url, record=record, evidence_verified=True
    )
    features = features_from_page(page, result, today=date(2026, 12, 28))
    assert set(features) == set(FEATURE_NAMES)
    assert features["official_domain"] == 1.0
    assert features["aggregator_domain"] == 0.0
    assert features["structured_date"] == 1.0
    assert features["explicit_target_year"] == 1.0
    assert features["evidence_verified"] == 1.0
    assert features["deadline_type_count"] > 0
    assert features["upcoming_deadline"] == 1.0
    assert features["is_pdf"] == 0.0


def test_features_mark_rejected_and_stale_pages() -> None:
    url = "https://guide.example.com/blog/scholarships"
    rejected = ExtractionResult(source_url=url, record=None, evidence_verified=False)
    no_record = features_from_page(
        _page(url, "Scholarship list for 2025. Applications have closed."),
        rejected,
        today=date(2026, 12, 28),
    )
    assert no_record["evidence_verified"] == 0.0
    assert no_record["stale_keyword"] == 1.0
    assert no_record["aggregator_domain"] == 1.0

    stale_url = "https://example.edu/deadline"
    stale_page = _page(stale_url, "Applications close October 30, 2024.", is_pdf=True)
    stale_record = _record(stale_url, date(2024, 10, 30))
    stale = features_from_page(
        stale_page,
        ExtractionResult(source_url=stale_url, record=stale_record, evidence_verified=True),
        today=date(2026, 12, 28),
    )
    assert stale["deadline_in_past"] == 1.0
    assert stale["is_pdf"] == 1.0


def test_features_from_program_accepts_stored_dict() -> None:
    program = {
        "source_url": "https://example.edu/a",
        "evidence_snippet": "Admission deadline: January 15, 2027.",
        "admission_deadline": date(2027, 1, 15),
        "docs_and_essays_json": [{"item": "Transcripts", "kind": "document"}],
        "program_name": "Graduate Scholarship",
    }
    features = features_from_program(program, today=date(2026, 12, 28))
    assert features["evidence_verified"] == 1.0
    assert features["upcoming_deadline"] == 1.0
    assert features["docs_count"] > 0


def _fixture_rows(directory: Path) -> Path:
    """Local test fixture only: synthetic feature vectors labeled for CV code paths."""
    rng_state = 12345
    rows = []
    for index in range(36):
        rng_state = (rng_state * 1103515245 + 12345) % (2**31)
        noise = (rng_state % 100) / 100.0
        if index % 3 == 0:
            label = ConfidenceLabel.HIGH.value
            features = {
                "official_domain": 1.0,
                "aggregator_domain": 0.0,
                "explicit_target_year": 1.0,
                "structured_date": 1.0,
                "stale_keyword": 0.0,
                "is_pdf": 0.0,
                "evidence_verified": 1.0,
                "snippet_length_ratio": round(0.4 + noise * 0.4, 3),
                "deadline_type_count": 0.33 + noise * 0.3,
                "days_to_earliest_deadline": round(0.2 + noise * 0.5, 3),
                "deadline_in_past": 0.0,
                "docs_count": round(noise * 0.5, 3),
                "title_present": 1.0,
                "upcoming_deadline": 1.0,
            }
        elif index % 3 == 1:
            label = ConfidenceLabel.VERIFY.value
            features = {
                "official_domain": float(index % 2),
                "aggregator_domain": float((index + 1) % 2),
                "explicit_target_year": round(noise * 0.4, 3),
                "structured_date": 0.0,
                "stale_keyword": round(noise * 0.3, 3),
                "is_pdf": 0.0,
                "evidence_verified": 0.0,
                "snippet_length_ratio": 0.0,
                "deadline_type_count": 0.0,
                "days_to_earliest_deadline": 0.0,
                "deadline_in_past": 0.0,
                "docs_count": round(noise * 0.2, 3),
                "title_present": 1.0,
                "upcoming_deadline": 0.0,
            }
        else:
            label = ConfidenceLabel.STALE.value
            features = {
                "official_domain": 1.0,
                "aggregator_domain": 0.0,
                "explicit_target_year": 0.0,
                "structured_date": 1.0,
                "stale_keyword": 0.8 + noise * 0.2,
                "is_pdf": float(index % 2),
                "evidence_verified": 1.0,
                "snippet_length_ratio": round(0.3 + noise * 0.3, 3),
                "deadline_type_count": 0.33,
                "days_to_earliest_deadline": 0.0,
                "deadline_in_past": 1.0,
                "docs_count": round(noise * 0.3, 3),
                "title_present": 1.0,
                "upcoming_deadline": 0.0,
            }
        rows.append({"url": f"https://fixture.test/{index}", "label": label, "features": features})
    path = directory / "fixture.jsonl"
    path.write_text("\n".join(json.dumps(row) for row in rows), encoding="utf-8")
    return path


def test_training_cv_and_artifact(tmp_path: Path) -> None:
    data = _fixture_rows(tmp_path)
    rows = load_dataset(data)
    assert len(rows) == 36
    artifacts = tmp_path / "artifacts"
    settings = Settings(
        ml_auto_rescore=False, ml_artifacts_dir=str(artifacts), ml_confidence_min_samples=12
    )
    metrics = run_training(
        data_path=data, artifacts_path=artifacts, settings=settings, min_samples=12
    )
    assert metrics["samples"] == 36
    assert metrics["cv_folds"] == 5
    assert metrics["selected_model"] in {"logistic_regression", "hist_gradient_boosting"}
    assert len(metrics["confusion_matrix"]) == 3
    assert metrics["feature_importance"]
    assert (artifacts / "confidence_model.joblib").exists()
    assert (artifacts / "confidence_metrics.json").exists()
    high = metrics["models"]["logistic_regression"]
    assert 0.0 <= high["macro_f1"] <= 1.0
    assert "High Confidence" in high["per_class"]

    features = rows[0]["features"]
    prediction = predict_from_features(
        features, settings=settings
    )
    assert prediction.model_used is True
    assert prediction.label in {
        ConfidenceLabel.HIGH.value,
        ConfidenceLabel.VERIFY.value,
        ConfidenceLabel.STALE.value,
    }
    assert 0.0 <= prediction.probability <= 1.0


def test_training_refuses_small_dataset(tmp_path: Path) -> None:
    data = _fixture_rows(tmp_path)
    settings = Settings(ml_auto_rescore=False, ml_artifacts_dir=str(tmp_path / "artifacts"))
    with pytest.raises(TrainingDataError):
        run_training(
            data_path=data,
            artifacts_path=tmp_path / "artifacts",
            settings=settings,
            min_samples=1000,
        )
    missing = tmp_path / "missing.jsonl"
    with pytest.raises(TrainingDataError):
        load_dataset(missing)


def test_guard_blocks_high_confidence_without_evidence(tmp_path: Path) -> None:
    features = {
        "official_domain": 1.0,
        "aggregator_domain": 0.0,
        "explicit_target_year": 1.0,
        "structured_date": 1.0,
        "stale_keyword": 0.0,
        "is_pdf": 0.0,
        "evidence_verified": 0.0,
        "snippet_length_ratio": 0.0,
        "deadline_type_count": 0.0,
        "days_to_earliest_deadline": 0.0,
        "deadline_in_past": 0.0,
        "docs_count": 0.0,
        "title_present": 1.0,
        "upcoming_deadline": 0.0,
    }
    prediction = predict_from_features(features)
    assert prediction.label == ConfidenceLabel.VERIFY.value
