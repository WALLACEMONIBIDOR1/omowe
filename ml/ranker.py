"""Hybrid semantic + structured feature fit ranker.

score = weighted average of:
- semantic_similarity: cosine similarity between ApplicantProfile and program text
  using a sentence-transformer model (normalized embeddings).
- gpa_margin: applicant GPA strength relative to the GPA scale (neutral when missing).
- funding_match: profile funding need vs program funding type.
- country_match: profile/tier countries vs program country.
- waiver_compatibility: required tests vs the waivers the applicant needs.
- choice_tier: match against first / second / third choice field, degree and country.

The score is a transparent fit score (0-1). It is never an admission probability.
Weights are user-adjustable and the weights used are saved in the breakdown.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from typing import Any

import numpy as np

from app.config import Settings, get_settings
from app.schemas import ApplicantProfile, FundingType

FEATURE_KEYS: tuple[str, ...] = (
    "semantic_similarity",
    "gpa_margin",
    "funding_match",
    "country_match",
    "waiver_compatibility",
    "choice_tier",
)
DEFAULT_WEIGHTS: dict[str, float] = {
    "semantic_similarity": 0.35,
    "gpa_margin": 0.10,
    "funding_match": 0.20,
    "country_match": 0.15,
    "waiver_compatibility": 0.05,
    "choice_tier": 0.15,
}

EmbedFn = Callable[[Sequence[str]], np.ndarray]


class RankerError(RuntimeError):
    pass


def normalize_weights(weights: dict[str, float] | None) -> dict[str, float]:
    """Validate and normalize weights. Unknown keys or all-zero weights are rejected."""
    merged = dict(DEFAULT_WEIGHTS)
    if weights:
        unknown = set(weights) - set(FEATURE_KEYS)
        if unknown:
            raise ValueError(f"Unknown fit weight keys: {', '.join(sorted(unknown))}")
        for key, value in weights.items():
            try:
                number = float(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"Weight {key} must be a number") from exc
            if number < 0:
                raise ValueError(f"Weight {key} must be zero or positive")
            merged[key] = number
    total = sum(merged.values())
    if total <= 0:
        raise ValueError("At least one fit weight must be greater than zero")
    return {key: merged[key] / total for key in FEATURE_KEYS}


def _tier_fields(profile: ApplicantProfile) -> list[tuple[float, Any]]:
    tiers: list[tuple[float, Any]] = []
    for factor, tier in (
        (1.0, profile.first_choice),
        (0.75, profile.second_choice),
        (0.5, profile.third_choice),
    ):
        if tier is not None:
            tiers.append((factor, tier))
    return tiers


def profile_text(profile: ApplicantProfile) -> str:
    parts: list[str] = []
    parts.extend(profile.choices)
    for _factor, tier in _tier_fields(profile):
        parts.extend([tier.field, tier.degree, tier.country, tier.notes])
    parts.extend(profile.strengths)
    parts.extend(profile.gaps)
    parts.extend(profile.countries)
    parts.append(f"funding need: {profile.funding_need.value}")
    parts.extend(profile.waivers)
    return " ".join(part.strip() for part in parts if part and part.strip())


def program_text(program: dict[str, Any]) -> str:
    docs = program.get("docs_and_essays") or program.get("docs_and_essays_json") or []
    doc_names = [
        str(item.get("item", "")) if isinstance(item, dict) else str(item) for item in docs
    ]
    parts = [
        str(program.get("institution") or ""),
        str(program.get("program_name") or ""),
        str(program.get("degree") or ""),
        str(program.get("country") or ""),
        f"funding: {program.get('funding_type') or 'unspecified'}",
        *doc_names,
    ]
    return " ".join(part.strip() for part in parts if part and part.strip())


def _text_tokens(text: str) -> set[str]:
    return {token for token in re.findall(r"[a-z0-9]+", text.lower()) if len(token) > 1}


def _country_match(profile: ApplicantProfile, program_country: str) -> float:
    country = (program_country or "").strip().lower()
    wanted = [c.strip().lower() for c in profile.countries if c and c.strip()]
    tier_countries = [
        tier.country.strip().lower()
        for _factor, tier in _tier_fields(profile)
        if tier.country and tier.country.strip()
    ]
    all_wanted = set(wanted) | set(tier_countries)
    if not all_wanted:
        return 0.5
    if not country:
        return 0.25
    if country in all_wanted:
        return 1.0
    if any(country in target or target in country for target in all_wanted):
        return 0.75
    return 0.0


def _funding_match(profile: ApplicantProfile, program_funding: str) -> float:
    need = profile.funding_need
    program_value = (program_funding or "unspecified").strip().lower()
    if need == FundingType.SELF:
        return 1.0
    if need == FundingType.FULL:
        return {"full": 1.0, "partial": 0.45, "self": 0.0}.get(program_value, 0.2)
    if need == FundingType.PARTIAL:
        return {"full": 1.0, "partial": 1.0, "self": 0.15}.get(program_value, 0.5)
    # Unspecified need: favor programs that offer some funding.
    return {"full": 0.8, "partial": 0.7, "self": 0.4}.get(program_value, 0.5)


def _waiver_keys(waivers: Sequence[str]) -> set[str]:
    keys: set[str] = set()
    for waiver in waivers:
        lowered = (waiver or "").lower()
        if "gre" in lowered or "gmat" in lowered:
            keys.add("gre")
        if any(word in lowered for word in ("english", "toefl", "ielts")):
            keys.add("english")
        if "fee" in lowered:
            keys.add("fee")
    return keys


def _waiver_compatibility(profile: ApplicantProfile, docs_text: str) -> float:
    keys = _waiver_keys(profile.waivers)
    if not keys:
        return 1.0
    lowered = docs_text.lower()
    scores: list[float] = []
    for key in keys:
        if key == "gre":
            requires_gre = bool(re.search(r"\b(gre|gmat)\b", lowered))
            scores.append(0.0 if requires_gre else 1.0)
        elif key == "english":
            requires_english = bool(
                re.search(
                    r"\b(toefl|ielts|english language|english proficiency)\b", lowered
                )
            )
            scores.append(0.0 if requires_english else 1.0)
        elif key == "fee":
            requires_fee = bool(re.search(r"\bapplication fee\b", lowered))
            scores.append(0.0 if requires_fee else 0.6)
        else:
            scores.append(0.5)
    return float(sum(scores) / len(scores))


def _gpa_margin(profile: ApplicantProfile) -> float:
    if profile.gpa is None:
        return 0.5
    normalized = profile.gpa / profile.gpa_scale
    # 0.60 of the scale maps to 0, full scale maps to 1.
    return float(min(max((normalized - 0.6) / 0.4, 0.0), 1.0))


def _choice_tier(profile: ApplicantProfile, program: dict[str, Any]) -> float:
    tiers = _tier_fields(profile)
    if not tiers:
        return 0.5
    p_tokens = _text_tokens(
        f"{program.get('program_name', '')} {program.get('degree', '')} "
        f"{program.get('institution', '')}"
    )
    p_degree = str(program.get("degree") or "").lower()
    p_country = str(program.get("country") or "").lower()
    best = 0.0
    for factor, tier in tiers:
        field_tokens = _text_tokens(tier.field)
        field_match = (
            len(field_tokens & p_tokens) / len(field_tokens) if field_tokens else 0.0
        )
        degree_match = 1.0 if tier.degree and tier.degree.lower() in p_degree else 0.0
        # "Master's" vs "PhD / Doctoral" are different degree levels.
        if tier.degree and p_degree and not degree_match:
            if ("master" in tier.degree.lower()) != ("master" in p_degree):
                degree_match = -0.5
        country_match = (
            1.0 if tier.country and tier.country.lower() == p_country else 0.0
        )
        raw = (field_match + max(degree_match, 0.0) + country_match) / 3.0
        if field_tokens and field_match == 0.0 and degree_match <= 0.0:
            raw = 0.0
        value = factor * (0.15 + 0.85 * min(max(raw, 0.0), 1.0))
        best = max(best, value)
    return float(min(max(best, 0.0), 1.0))


class HybridFitRanker:
    """Hybrid sentence-transformer + structured feature fit ranker."""

    def __init__(
        self,
        settings: Settings | None = None,
        *,
        embed_fn: EmbedFn | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self._embed_fn = embed_fn
        self._model: Any = None
        self._cache: dict[str, np.ndarray] = {}

    # ── Embeddings ───────────────────────────────────────────────────

    def _load_model(self) -> Any:
        if self._model is None:
            try:
                from sentence_transformers import SentenceTransformer
            except Exception as exc:  # pragma: no cover - depends on environment
                raise RankerError(
                    "sentence-transformers is not available. Install requirements.txt."
                ) from exc
            self._model = SentenceTransformer(self.settings.ml_embedding_model)
        return self._model

    def embed(self, texts: Sequence[str]) -> np.ndarray:
        """Return L2-normalized embeddings for the given texts (cached by content)."""
        if self._embed_fn is not None:
            vectors = np.asarray(self._embed_fn(list(texts)), dtype=float)
            norms = np.linalg.norm(vectors, axis=1, keepdims=True)
            norms[norms == 0] = 1.0
            return vectors / norms
        missing = [text for text in texts if self._key(text) not in self._cache]
        unique = list(dict.fromkeys(missing))
        if unique:
            model = self._load_model()
            vectors = model.encode(unique, normalize_embeddings=True)
            for text, vector in zip(unique, vectors, strict=True):
                self._cache[self._key(text)] = np.asarray(vector, dtype=float)
        return np.vstack([self._cache[self._key(text)] for text in texts])

    @staticmethod
    def _key(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    # ── Scoring ──────────────────────────────────────────────────────

    def score_program(
        self,
        profile: ApplicantProfile,
        program: dict[str, Any],
        *,
        weights: dict[str, float] | None = None,
        similarity: float | None = None,
    ) -> dict[str, Any]:
        """Score one program. Returns the breakdown dict with final_score."""
        used_weights = normalize_weights(weights)
        docs = program.get("docs_and_essays") or program.get("docs_and_essays_json") or []
        docs_text = " ".join(
            str(item.get("item", "")) if isinstance(item, dict) else str(item)
            for item in docs
        )
        if similarity is None:
            vectors = self.embed([profile_text(profile), program_text(program)])
            similarity = float(np.clip(np.dot(vectors[0], vectors[1]), 0.0, 1.0))
        features: dict[str, float] = {
            "semantic_similarity": float(min(max(similarity, 0.0), 1.0)),
            "gpa_margin": _gpa_margin(profile),
            "funding_match": _funding_match(profile, str(program.get("funding_type") or "")),
            "country_match": _country_match(profile, str(program.get("country") or "")),
            "waiver_compatibility": _waiver_compatibility(profile, docs_text),
            "choice_tier": _choice_tier(profile, program),
        }
        weighted = {key: round(features[key] * used_weights[key], 4) for key in FEATURE_KEYS}
        final_score = round(sum(weighted.values()), 4)
        return {
            **{key: round(features[key], 4) for key in FEATURE_KEYS},
            "final_score": final_score,
            "weights": used_weights,
            "weighted": weighted,
        }

    def score_programs(
        self,
        profile: ApplicantProfile,
        programs: Sequence[dict[str, Any]],
        *,
        weights: dict[str, float] | None = None,
    ) -> list[dict[str, Any]]:
        """Score many programs with one batched embedding call.

        Returns rows: {program_id, fit_score, breakdown}, ordered by fit_score desc.
        """
        if not programs:
            return []
        used_weights = normalize_weights(weights)
        profile_t = profile_text(profile)
        program_ts = [program_text(program) for program in programs]
        vectors = self.embed([profile_t, *program_ts])
        profile_vec = vectors[0]
        sims = np.clip(vectors[1:] @ profile_vec, 0.0, 1.0)
        rows: list[dict[str, Any]] = []
        for program, similarity in zip(programs, sims, strict=True):
            breakdown = self.score_program(
                profile, program, weights=used_weights, similarity=float(similarity)
            )
            rows.append(
                {
                    "program_id": str(program.get("program_id") or ""),
                    "fit_score": breakdown["final_score"],
                    "breakdown": breakdown,
                }
            )
        rows.sort(key=lambda row: (-row["fit_score"], row["program_id"]))
        for index, row in enumerate(rows, start=1):
            row["rank_position"] = index
        return rows
