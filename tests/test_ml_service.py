"""ML service + repository ML-field wiring tests with local fixtures only."""

from __future__ import annotations

import hashlib
import re
from datetime import UTC, date, datetime

import numpy as np

from app.config import Settings
from app.schemas import (
    ApplicantProfile,
    ConfidenceLabel,
    FundingType,
    ProgramRecord,
    UserStatus,
)
from db.repository import Repository, make_engine
from ml.feedback_reranker import FEATURE_KEYS
from ml.ranker import HybridFitRanker
from ml.service import MLService


def _fake_embed(texts: list[str]) -> np.ndarray:
    dims = 24
    matrix = np.zeros((len(texts), dims))
    for row, text in enumerate(texts):
        for token in re.findall(r"[a-z]+", text.lower()):
            bucket = int(hashlib.sha256(token.encode()).hexdigest(), 16) % dims
            matrix[row, bucket] += 1.0
    return matrix


def _record(url: str, *, deadline: date, funding: FundingType, country: str) -> ProgramRecord:
    return ProgramRecord(
        source_url=url,
        canonical_url=url,
        institution="Example University",
        program_name="Master of Data Science",
        degree="Master's",
        country=country,
        funding_type=funding,
        admission_deadline=deadline,
        evidence_snippet="Admission deadline: 15 January 2027.",
        docs_and_essays=[
            {
                "item": "Personal statement",
                "kind": "essay",
                "required": True,
                "evidence_snippet": "",
            },
            {
                "item": "Transcripts",
                "kind": "document",
                "required": True,
                "evidence_snippet": "",
            },
        ],
        confidence_label=ConfidenceLabel.HIGH,
        confidence_score=0.8,
        scraped_at=datetime(2026, 6, 1, tzinfo=UTC),
    )


def _setup(tmp_path):
    url = f"sqlite:///{tmp_path / 'ml.db'}"
    repo = Repository(make_engine(url))
    repo.init_db()
    workspace = repo.get_or_create_workspace("ml@example.com")
    profile = ApplicantProfile(
        first_choice={"field": "Data Science", "degree": "Master's", "country": "Canada"},
        gpa=3.8,
        gpa_scale=4.0,
        countries=["Canada"],
        funding_need=FundingType.FULL,
    )
    repo.upsert_profile(workspace.id, profile)
    programs = []
    for index, (country, funding, deadline) in enumerate(
        [
            ("Canada", FundingType.FULL, date(2027, 1, 15)),
            ("Germany", FundingType.PARTIAL, date(2027, 4, 10)),
            ("Canada", FundingType.FULL, date(2027, 1, 16)),
            ("Australia", FundingType.SELF, date(2027, 8, 1)),
        ]
    ):
        program, _ = repo.upsert_program(
            _record(
                f"https://example{index}.edu/scholarships",
                deadline=deadline,
                funding=funding,
                country=country,
            ),
            workspace_id=workspace.id,
        )
        programs.append(program)
    settings = Settings(
        database_url=url,
        ml_auto_rescore=False,
        ml_artifacts_dir=str(tmp_path / "artifacts"),
    )
    service = MLService(
        repo, settings=settings, ranker=HybridFitRanker(settings, embed_fn=_fake_embed)
    )
    return repo, workspace.id, programs, service


def test_rescore_writes_ml_fields_and_keeps_user_state(tmp_path) -> None:
    repo, workspace_id, programs, service = _setup(tmp_path)
    first = programs[0]
    repo.update_workspace_program(
        workspace_id,
        first.id,
        user_status=UserStatus.SHORTLIST,
        manual_overrides={"institution": "My University"},
    )
    result = service.rescore_workspace(workspace_id, today=date(2027, 1, 10))
    assert result["scored"] == 4
    assert abs(sum(result["weights"].values()) - 1.0) < 1e-9
    assert result["risk_counts"]
    rows = repo.list_workspace_programs(workspace_id)
    for row in rows:
        assert row["fit_score"] is not None and 0.0 <= row["fit_score"] <= 1.0
        assert row["risk_tier"] in {"Low", "Moderate", "High"}
        assert row["rank_position"] is not None
        breakdown = row["score_breakdown"]
        for key in FEATURE_KEYS:
            assert key in breakdown
        assert "risk_reason" in breakdown
        assert "rank_delta" in breakdown
    ranks = sorted(row["rank_position"] for row in rows)
    assert ranks == [1, 2, 3, 4]
    effective = repo.get_effective_program(workspace_id, first.id)
    assert effective is not None
    assert effective["user_status"] == "shortlist"
    assert effective["manual_overrides"] == {"institution": "My University"}
    assert effective["institution"] == "My University"
    # Bottleneck week: two programs share the week of 2027-01-15 / 2027-01-16.
    assert result["bottleneck_weeks"]
    # A program with an upcoming deadline gets a recommended start date.
    assert all(row["recommended_start_date"] is not None for row in rows)

    summary = service.summary(workspace_id)
    assert summary["program_count"] == 4
    assert summary["risk_counts"]
    assert summary["weights"]


def test_rescore_requires_profile(tmp_path) -> None:
    repo, workspace_id, _programs, service = _setup(tmp_path)
    workspace_b = repo.get_or_create_workspace("empty@example.com")
    try:
        service.rescore_workspace(workspace_b.id)
    except Exception as exc:
        assert "profile" in str(exc).lower()
    else:
        raise AssertionError("expected an error without a profile")


def test_repository_ml_update_can_clear_start_date(tmp_path) -> None:
    repo, workspace_id, programs, _service = _setup(tmp_path)
    link = repo.update_workspace_program_ml(
        workspace_id,
        programs[0].id,
        fit_score=0.5,
        score_breakdown={"a": 1},
        risk_tier="Low",
        recommended_start_date=date(2027, 1, 1),
        rank_position=1,
    )
    assert link.recommended_start_date == date(2027, 1, 1)
    link = repo.update_workspace_program_ml(
        workspace_id,
        programs[0].id,
        fit_score=0.5,
        score_breakdown={"a": 1},
        risk_tier="Low",
        recommended_start_date=None,
        rank_position=1,
    )
    assert link.recommended_start_date is None


def test_evaluation_returns_defaults_without_metrics(tmp_path) -> None:
    _repo, _workspace_id, _programs, service = _setup(tmp_path)
    evaluation = service.evaluation()
    assert evaluation["artifact_available"] is False
    assert evaluation["metrics"] is None
    assert abs(sum(evaluation["default_weights"].values()) - 1.0) < 1e-9
