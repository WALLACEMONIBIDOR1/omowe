"""Conversational Profiler Agent.

Collects an applicant profile across multiple turns and validates every LLM
reply with the ``ApplicantProfile`` Pydantic model. Unknown values stay empty;
the agent never invents data.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import Any

from agent import llm
from app.schemas import ApplicantProfile, ChatMessage, FundingType, ProfilerTurn

SYSTEM_PROMPT = """You are Omowe's Profiler Agent. You collect the applicant's profile for \
scholarship and graduate program search.

Fields to collect:
- first_choice, second_choice, third_choice: objects {field, degree, country, notes}
- gpa (number) and gpa_scale (for example 4.0 or 5.0)
- strengths: list of strings; gaps: list of strings
- countries: list of preferred study countries
- funding_need: "full", "partial", "self" or "unspecified"
- waivers: list of test waivers the user needs (for example "GRE waiver")
- target_min, target_max: target number of programs, between 3 and 150

Rules:
- Ask for at most two missing items per turn. Keep replies under 60 words.
- Never invent or guess values. Only set fields the user stated or clearly implied.
- When the user gives a range like "10 to 12", set target_min=10, target_max=12, \
targets_set=true.
- If the user says "5" for the target count, set target_min=5 and target_max=5.
- Reply with JSON only. Use this exact shape:
  {"reply": "short reply to the user", "profile": { ... only the fields you know now ... }}
- The profile object may be partial. Omit fields you do not know.
- When first_choice, gpa, countries, funding_need and the target range are known, \
confirm the profile briefly and tell the user to start a run.
"""

CompletionFn = Callable[[list[ChatMessage]], Awaitable[str]]
MAX_HISTORY_MESSAGES = 24


class ProfileParseError(ValueError):
    """Raised when the LLM output cannot be parsed into an ApplicantProfile."""


def extract_json_object(raw: str) -> dict[str, Any]:
    """Parse a JSON object from raw LLM text, tolerating markdown code fences."""
    text = raw.strip()
    if text.startswith("```"):
        lines = [line for line in text.splitlines() if not line.strip().startswith("```")]
        text = "\n".join(lines).strip()
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        start = text.find("{")
        if start == -1:
            raise ProfileParseError("No JSON object in LLM reply") from None
        try:
            parsed, _ = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError as exc:
            raise ProfileParseError(f"Invalid JSON in LLM reply: {exc}") from exc
    if not isinstance(parsed, dict):
        raise ProfileParseError("LLM reply JSON must be an object")
    return parsed


def _merge_list(existing: list[Any], new: Any) -> list[Any]:
    merged = list(existing)
    if not isinstance(new, list):
        return merged
    for item in new:
        if isinstance(item, str):
            item = item.strip()
            if not item:
                continue
        if item not in merged:
            merged.append(item)
    return merged


def merge_profile(current: ApplicantProfile, update: dict[str, Any]) -> ApplicantProfile:
    """Merge a partial LLM profile update into the current profile and validate it."""
    base: dict[str, Any] = current.model_dump(mode="python")
    for key, value in update.items():
        if key in {"first_choice", "second_choice", "third_choice"}:
            if value is None:
                continue
            if not isinstance(value, dict):
                raise ProfileParseError(f"{key} must be an object or null")
            existing = dict(base.get(key) or {})
            for sub_key, sub_value in value.items():
                if sub_value not in (None, ""):
                    existing[sub_key] = sub_value
            base[key] = existing or None
        elif key in {"choices", "strengths", "gaps", "countries", "waivers"}:
            base[key] = _merge_list(base.get(key) or [], value)
        elif key == "funding_need":
            if isinstance(value, str) and value.strip():
                lowered = value.strip().lower()
                if lowered != FundingType.UNSPECIFIED.value:
                    base[key] = lowered
        elif key in {"gpa", "gpa_scale", "target_min", "target_max"}:
            if value is not None:
                base[key] = value
                if key in {"target_min", "target_max"}:
                    base["targets_set"] = True
        elif key == "targets_set":
            if value is True:
                base[key] = True
        elif key == "reply":
            continue
        elif key in ApplicantProfile.model_fields:
            if value is not None:
                base[key] = value
        else:
            raise ProfileParseError(f"Unknown profile field: {key}")
    try:
        return ApplicantProfile.model_validate(base)
    except ValueError as exc:
        raise ProfileParseError(f"Profile validation failed: {exc}") from exc


def compute_missing_fields(profile: ApplicantProfile) -> list[str]:
    """Return the key items the Profiler Agent still needs to ask about."""
    missing: list[str] = []
    first = profile.first_choice
    if first is None or not first.field.strip():
        missing.append("first_choice")
    if profile.gpa is None:
        missing.append("gpa")
    has_country = bool(profile.countries) or bool(first and first.country.strip())
    if not has_country:
        missing.append("countries")
    if profile.funding_need == FundingType.UNSPECIFIED:
        missing.append("funding_need")
    if not profile.targets_set:
        missing.append("target_range")
    return missing


def parse_profiler_output(
    raw: str, current: ApplicantProfile | None = None
) -> tuple[str, ApplicantProfile]:
    """Parse one LLM reply into (reply_text, validated_profile)."""
    data = extract_json_object(raw)
    reply = data.get("reply")
    if not isinstance(reply, str) or not reply.strip():
        raise ProfileParseError("LLM reply has no 'reply' text")
    update = data.get("profile", {})
    if update is None:
        update = {}
    if not isinstance(update, dict):
        raise ProfileParseError("LLM reply 'profile' must be an object")
    profile = merge_profile(current or ApplicantProfile(), update)
    return reply.strip(), profile


class ProfilerAgent:
    """Multi-turn profile intake backed by the configured LLM."""

    def __init__(self, completion: CompletionFn | None = None) -> None:
        self._completion = completion or llm.complete

    async def next_turn(
        self,
        history: list[ChatMessage],
        user_message: str,
        current_profile: ApplicantProfile | None = None,
    ) -> ProfilerTurn:
        """Run one turn: append the user message, call the LLM, validate output."""
        current_profile = current_profile or ApplicantProfile()
        messages: list[ChatMessage] = [ChatMessage(role="system", content=SYSTEM_PROMPT)]
        messages.extend(history[-MAX_HISTORY_MESSAGES:])
        messages.append(ChatMessage(role="user", content=user_message))

        last_error = ""
        for attempt in range(2):
            attempt_messages = messages
            if attempt > 0:
                attempt_messages = [
                    *messages,
                    ChatMessage(
                        role="user",
                        content=(
                            "Your previous reply was invalid: "
                            f"{last_error}. Reply with valid JSON only, using the exact shape."
                        ),
                    ),
                ]
            raw = await self._completion(attempt_messages)
            try:
                reply, profile = parse_profiler_output(raw, current_profile)
            except ProfileParseError as exc:
                last_error = str(exc)
                continue
            missing = compute_missing_fields(profile)
            return ProfilerTurn(
                reply=reply, profile=profile, missing_fields=missing, ready=not missing
            )
        raise ProfileParseError(f"Profiler LLM output failed validation: {last_error}")
