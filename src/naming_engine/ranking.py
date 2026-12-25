"""Ranking of filtered candidates by seed relevance, length and sound."""

from __future__ import annotations

from typing import Any

from naming_engine.models import CandidateSeed, Ranking
from naming_engine.relevance import Tie

RANKING_DEFAULTS: dict[str, Any] = {
    "weights": {"relevance": 0.6, "length": 0.25, "phonetic": 0.15},
    # Names up to preferred_length letters score 1; each extra letter costs length_penalty.
    "preferred_length": 6,
    "length_penalty": 0.12,
    # A weaker tie than this counts as no tie to the seeds.
    "min_relevance": 0.15,
    # False drops words with no tie to the seeds; true ranks them after every related word.
    "keep_unrelated": False,
    # The seeds themselves are already known, so they are not offered back as names.
    "include_seeds": False,
}


def ranking_settings(profile_ranking: dict[str, Any]) -> dict[str, Any]:
    settings = {**RANKING_DEFAULTS, **profile_ranking}
    settings["weights"] = {**RANKING_DEFAULTS["weights"], **profile_ranking.get("weights", {})}
    return settings


def relevance_of(seed: CandidateSeed, ties: dict[str, Tie]) -> float:
    """The stronger of the word's WordNet tie and the generator's own evidence."""
    tie = ties.get(seed.normalized_name)
    evidence = float(seed.generation_meta.get("relevance") or 0.0)
    return max(tie.score if tie else 0.0, evidence)


def rank(name: str, phonetic: float, relevance: float | None, settings: dict[str, Any]) -> Ranking:
    """Combine the scores. Relevance is None when the brief has no seeds."""
    weights = settings["weights"]
    over = max(0, len(name) - int(settings["preferred_length"]))
    length_fit = max(0.0, 1.0 - over * float(settings["length_penalty"]))
    parts = [(weights["length"], length_fit), (weights["phonetic"], phonetic)]
    if relevance is not None:
        parts.append((weights["relevance"], relevance))
    score = sum(w * value for w, value in parts) / (sum(w for w, _ in parts) or 1.0)
    if relevance is not None and relevance < settings["min_relevance"]:
        score -= 1.0  # Related words score 0 to 1, so every one of them comes first.
    return Ranking(
        score=round(score, 4),
        relevance=None if relevance is None else round(relevance, 4),
        length_fit=round(length_fit, 4),
    )
