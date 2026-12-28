"""Ranking, hard registry gate, and composite objective scoring for candidates."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from naming_engine.models import CandidateSeed, Ranking, TasteRule
from naming_engine.quality import assess_quality, estimate_syllables, levenshtein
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

BLOCKING_COLLISION_STATUSES: frozenset[str] = frozenset({"taken", "active_collision", "blocked"})

COMPOSITE_WEIGHTS: dict[str, float] = {
    "quality": 0.45,
    "dictation": 0.30,
    "feedback_alignment": 0.25,
}


@dataclass(frozen=True)
class RegistryGateResult:
    passed: bool
    disqualify_reasons: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class CompositeScoreBreakdown:
    name: str
    registry_gate: str  # "PASS" or "FAIL"
    registry_gate_passed: bool
    disqualify_reasons: list[str]
    quality_score: float  # 0-100
    dictation_score: float  # 0-100
    feedback_alignment_score: float  # 0-100
    composite_score: float  # 0-100
    quality_passed: bool
    quality_flags: list[str]
    weights: dict[str, float]
    notes: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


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


def evaluate_registry_gate(
    collisions: dict[str, Any] | None,
    required_surfaces: Sequence[str],
) -> RegistryGateResult:
    """Hard gate: any required primary registry with a blocking collision disqualifies the name."""
    colls = collisions or {}
    reasons: list[str] = []
    for surface in required_surfaces:
        if surface == "homebrew":
            continue
        info = colls.get(surface)
        if info is None:
            continue
        status = info.status if hasattr(info, "status") else info.get("status")
        if status in BLOCKING_COLLISION_STATUSES:
            reasons.append(f"registry_taken:{surface}")
    return RegistryGateResult(passed=not reasons, disqualify_reasons=reasons)


def score_dictation(dictation_info: dict[str, Any] | None) -> tuple[float, bool, str]:
    """Map a dictation result to (0-100 score, hard_fail, note)."""
    if not dictation_info:
        return 50.0, False, "dictation_not_tested"
    status = str(dictation_info.get("status") or "not_tested")
    if status == "passed":
        return 100.0, False, "dictation_exact_pass"
    if status == "not_tested":
        return 50.0, False, "dictation_not_tested"
    if dictation_info.get("replacement_safe") or dictation_info.get("suggested_replacement"):
        return 75.0, False, "dictation_safe_rare_replacement"
    return 0.0, True, "dictation_common_word_collision"


def _matches_rule(norm: str, rule: TasteRule) -> bool:
    pat = rule.pattern_or_text.strip()
    if not pat:
        return False
    low = pat.lower()
    if rule.rule_type == "exact":
        return norm == low
    if rule.rule_type == "prefix":
        return norm.startswith(low)
    if rule.rule_type == "suffix":
        return norm.endswith(low)
    if rule.rule_type == "regex":
        return bool(re.search(pat, norm))
    return False


def score_feedback_alignment(
    name: str,
    reviews: Sequence[dict[str, Any]] = (),
    taste_rules: Sequence[TasteRule] = (),
) -> tuple[float, list[str]]:
    """Calibrate 0-100 alignment against stored human_reviews and taste_rules."""
    norm = name.strip().lower()
    score = 75.0
    notes: list[str] = []

    positives: list[str] = []
    negatives: list[str] = []
    for rev in reviews:
        rev_name = str(rev.get("normalized_name") or rev.get("name") or "").strip().lower()
        verdict = str(rev.get("verdict") or "").strip().lower()
        if not rev_name:
            continue
        if verdict in ("liked", "shortlisted", "locked"):
            positives.append(rev_name)
        elif verdict == "rejected":
            negatives.append(rev_name)

    if norm in negatives:
        return 0.0, ["previously_rejected"]

    if positives:
        pos_syls = {estimate_syllables(p) for p in positives}
        if estimate_syllables(norm) in pos_syls:
            score += 8.0
            notes.append("matches_liked_syllable_band")
        avg_len = sum(len(p) for p in positives) / len(positives)
        if abs(len(norm) - avg_len) <= 1.5:
            score += 7.0
            notes.append("matches_liked_length_band")
        if norm in positives:
            score += 10.0
            notes.append("previously_liked")

    if negatives:
        neg_suffixes_3 = {n[-3:] for n in negatives if len(n) >= 5}
        neg_suffixes_2 = {n[-2:] for n in negatives if len(n) >= 5}
        close_neg = [n for n in negatives if levenshtein(norm, n) <= 2]
        if close_neg:
            score -= 30.0
            notes.append(f"close_to_rejected:{close_neg[0]}")
        elif len(norm) >= 5 and norm[-3:] in neg_suffixes_3:
            score -= 22.0
            notes.append(f"shares_rejected_suffix:-{norm[-3:]}")
        elif len(norm) >= 5 and norm[-2:] in neg_suffixes_2:
            same_count = sum(1 for n in negatives if len(n) >= 5 and n.endswith(norm[-2:]))
            if same_count >= 2:
                score -= 18.0
                notes.append(f"shares_rejected_suffix:-{norm[-2:]}")

    for rule in taste_rules:
        if rule.polarity == "exclude" and _matches_rule(norm, rule):
            score -= 40.0
            notes.append(f"violates_exclude_rule:{rule.pattern_or_text}")
        elif rule.polarity == "prefer" and _matches_rule(norm, rule):
            score += 10.0
            notes.append(f"matches_prefer_rule:{rule.pattern_or_text}")

    return round(min(100.0, max(0.0, score)), 2), notes


def score_candidate_composite(
    name: str,
    *,
    collisions: dict[str, Any] | None = None,
    required_surfaces: Sequence[str] = (),
    dictation_info: dict[str, Any] | None = None,
    reviews: Sequence[dict[str, Any]] = (),
    taste_rules: Sequence[TasteRule] = (),
    suite_anchors: Sequence[str] = (),
    tone_profile: str = "organic_grounded",
    max_syllables: int = 2,
    weights: dict[str, float] | None = None,
) -> CompositeScoreBreakdown:
    """Compute a transparent 0-100 composite score with hard registry and dictation gates."""
    active_weights = {**COMPOSITE_WEIGHTS, **(weights or {})}
    gate = evaluate_registry_gate(collisions, required_surfaces)
    quality = assess_quality(
        name,
        suite_anchors=suite_anchors,
        tone_profile=tone_profile,
        max_syllables=max_syllables,
    )
    quality_score = round(quality.overall * 100.0, 2)
    dictation_score, dictation_hard_fail, dictation_note = score_dictation(dictation_info)
    feedback_score, feedback_notes = score_feedback_alignment(name, reviews, taste_rules)

    disqualify_reasons = list(gate.disqualify_reasons)
    notes = [dictation_note, *feedback_notes]
    if dictation_hard_fail:
        disqualify_reasons.append("dictation_common_word_collision")
    if "previously_rejected" in feedback_notes:
        disqualify_reasons.append("previously_rejected")

    if not gate.passed or dictation_hard_fail or "previously_rejected" in feedback_notes:
        composite = 0.0
    else:
        total_w = sum(active_weights.values()) or 1.0
        composite = round(
            (
                active_weights["quality"] * quality_score
                + active_weights["dictation"] * dictation_score
                + active_weights["feedback_alignment"] * feedback_score
            )
            / total_w,
            2,
        )

    return CompositeScoreBreakdown(
        name=name.strip().lower(),
        registry_gate="PASS" if gate.passed else "FAIL",
        registry_gate_passed=gate.passed,
        disqualify_reasons=disqualify_reasons,
        quality_score=quality_score,
        dictation_score=dictation_score,
        feedback_alignment_score=feedback_score,
        composite_score=composite,
        quality_passed=quality.passed,
        quality_flags=list(quality.flags),
        weights=active_weights,
        notes=notes,
    )
