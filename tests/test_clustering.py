"""Clustering and risk forecasting tests with local date fixtures."""

from __future__ import annotations

from datetime import date

from ml.clustering import (
    forecast_program,
    forecast_programs,
    lead_days_for,
    workload_effort_score,
)

TODAY = date(2027, 1, 10)


def _program(
    program_id: str,
    deadline: date | None,
    docs: list[dict[str, object]] | None = None,
    confidence: str = "High Confidence",
) -> dict[str, object]:
    return {
        "program_id": program_id,
        "admission_deadline": deadline,
        "funding_deadline": None,
        "priority_deadline": None,
        "docs_and_essays": docs or [],
        "confidence_label": confidence,
    }


def test_effort_score_and_lead_days() -> None:
    light = _program("a", date(2027, 6, 1), [{"item": "CV / resume", "kind": "document"}])
    heavy = _program(
        "b",
        date(2027, 6, 1),
        [
            {"item": "Personal statement", "kind": "essay"},
            {"item": "Research proposal", "kind": "essay"},
            {"item": "Recommendation letters", "kind": "document"},
            {"item": "Transcripts", "kind": "document"},
            {"item": "GRE / GMAT", "kind": "test"},
        ],
    )
    assert workload_effort_score(heavy) > workload_effort_score(light)
    assert lead_days_for(workload_effort_score(heavy)) > lead_days_for(
        workload_effort_score(light)
    )
    assert 7 <= lead_days_for(100.0) <= 90


def test_verify_manually_adds_buffer() -> None:
    docs = [{"item": "Transcripts", "kind": "document"}]
    high = _program("a", date(2027, 6, 1), docs, confidence="High Confidence")
    verify = _program("a", date(2027, 6, 1), docs, confidence="Verify Manually")
    assert workload_effort_score(verify) > workload_effort_score(high)


def test_bottleneck_week_detection() -> None:
    programs = [
        _program("a", date(2027, 1, 20)),
        _program("b", date(2027, 1, 22)),
        _program("c", date(2027, 4, 15)),
    ]
    result = forecast_programs(programs, today=TODAY)
    bottleneck = result["bottleneck_weeks"]
    assert len(bottleneck) == 1
    assert bottleneck[0]["deadline_count"] == 2
    assert result["weeks"] and [w["bottleneck"] for w in result["weeks"]].count(True) == 1
    assert result["programs"]["c"]["bottleneck_week"] is False


def test_risk_tiers_and_recommended_start_date() -> None:
    heavy_docs = [
        {"item": "Personal statement", "kind": "essay"},
        {"item": "Research proposal", "kind": "essay"},
        {"item": "Recommendation letters", "kind": "document"},
    ]
    soon = forecast_program(_program("soon", date(2027, 1, 12), heavy_docs), today=TODAY)
    later = forecast_program(_program("later", date(2027, 6, 1), heavy_docs), today=TODAY)
    assert soon["risk_tier"] == "High"
    assert later["risk_tier"] == "Low"
    assert soon["recommended_start_date"] == TODAY
    assert later["recommended_start_date"] < date(2027, 6, 1)
    assert later["recommended_start_date"] >= TODAY


def test_no_future_deadline_is_low_risk_with_no_start_date() -> None:
    forecast = forecast_program(_program("past", date(2025, 1, 1)), today=TODAY)
    assert forecast["risk_tier"] == "Low"
    assert forecast["recommended_start_date"] is None
    assert forecast["reason"] == "No upcoming deadline"
    assert forecast_program(_program("none", None), today=TODAY)["recommended_start_date"] is None


def test_bottleneck_bumps_risk_one_tier() -> None:
    programs = [
        _program("a", date(2027, 4, 15)),
        _program("b", date(2027, 4, 16)),
    ]
    baseline = forecast_program(programs[0], today=TODAY)
    in_bottleneck = forecast_programs(programs, today=TODAY)["programs"]["a"]
    assert baseline["risk_tier"] == "Low"
    assert in_bottleneck["risk_tier"] == "Moderate"
    assert in_bottleneck["bottleneck_week"] is True
