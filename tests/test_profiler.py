"""Profiler tests: JSON parsing, profile merge, validation, missing fields.

LLM calls are replaced with local fixtures; no network is used.
"""

from __future__ import annotations

import asyncio

import pytest

from agent.profiler import (
    ProfileParseError,
    ProfilerAgent,
    compute_missing_fields,
    merge_profile,
    parse_profiler_output,
)
from app.schemas import ApplicantProfile, ChatMessage, FundingType


def test_parse_output_merges_partial_update_into_validated_profile() -> None:
    current = ApplicantProfile(
        first_choice={"field": "Computer Science", "degree": "Master's", "country": ""},
        gpa=3.6,
        countries=["Germany"],
    )
    raw = (
        "```json\n"
        '{"reply": "Which countries do you prefer?", '
        '"profile": {"first_choice": {"country": "Germany"}, '
        '"funding_need": "full", "target_min": 10, "target_max": 12, '
        '"waivers": ["GRE waiver"]}}\n'
        "```"
    )
    reply, profile = parse_profiler_output(raw, current)
    assert reply == "Which countries do you prefer?"
    assert profile.first_choice is not None
    assert profile.first_choice.field == "Computer Science"
    assert profile.first_choice.country == "Germany"
    assert profile.funding_need == FundingType.FULL
    assert profile.target_min == 10 and profile.target_max == 12
    assert profile.targets_set is True
    assert profile.waivers == ["GRE waiver"]
    # Existing values are kept when the update omits them.
    assert profile.gpa == 3.6
    assert profile.countries == ["Germany"]


def test_parse_output_rejects_inverted_target_range() -> None:
    raw = '{"reply": "ok", "profile": {"target_min": 20, "target_max": 5}}'
    with pytest.raises(ProfileParseError):
        parse_profiler_output(raw)


def test_parse_output_rejects_unknown_profile_field() -> None:
    raw = '{"reply": "ok", "profile": {"favourite_colour": "blue"}}'
    with pytest.raises(ProfileParseError):
        parse_profiler_output(raw)


def test_parse_output_rejects_bad_json_and_missing_reply() -> None:
    with pytest.raises(ProfileParseError):
        parse_profiler_output("not json at all")
    with pytest.raises(ProfileParseError):
        parse_profiler_output('{"profile": {}}')


def test_merge_does_not_drop_existing_lists_or_guess_values() -> None:
    current = ApplicantProfile(countries=["Canada"], strengths=["Research"])
    merged = merge_profile(
        current,
        {"countries": ["Canada", "Germany"], "strengths": [], "funding_need": "unspecified"},
    )
    assert merged.countries == ["Canada", "Germany"]
    assert merged.strengths == ["Research"]
    assert merged.funding_need == FundingType.UNSPECIFIED
    assert merged.gpa is None


def test_missing_fields_and_ready_flag() -> None:
    empty = ApplicantProfile()
    assert set(compute_missing_fields(empty)) == {
        "first_choice",
        "gpa",
        "countries",
        "funding_need",
        "target_range",
    }
    complete = ApplicantProfile(
        first_choice={"field": "Data Science", "degree": "Master's", "country": "Canada"},
        gpa=3.8,
        gpa_scale=4.0,
        funding_need=FundingType.PARTIAL,
        target_min=5,
        target_max=8,
    )
    assert compute_missing_fields(complete) == []


def test_profiler_agent_retries_invalid_llm_reply_then_succeeds() -> None:
    replies = [
        "this is not json",
        '{"reply": "What is your GPA?", "profile": {"first_choice": {"field": "Law"}}}',
    ]
    calls: list[list[ChatMessage]] = []

    async def fake_completion(messages: list[ChatMessage]) -> str:
        calls.append(messages)
        return replies[len(calls) - 1]

    agent = ProfilerAgent(completion=fake_completion)
    turn = asyncio.run(
        agent.next_turn([], "I want to study Law", ApplicantProfile())
    )
    assert len(calls) == 2
    assert turn.reply == "What is your GPA?"
    assert turn.profile.first_choice is not None
    assert turn.profile.first_choice.field == "Law"
    assert turn.ready is False
    assert "first_choice" not in turn.missing_fields
    assert turn.missing_fields
