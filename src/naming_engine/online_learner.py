"""Online taste calibration, source weighting, and history-gated validation."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from naming_engine.quality import estimate_syllables, levenshtein

REASON_TAG_CHOICES: tuple[tuple[str, str], ...] = (
    ("too_long", "too long"),
    ("archaic", "archaic"),
    ("sounds_like_other", "sounds like another word"),
    ("too_close_owned", "too close to an owned name"),
    ("wrong_feel", "wrong feel"),
)
VALID_REASON_TAGS: frozenset[str] = frozenset(key for key, _ in REASON_TAG_CHOICES)

_ARCHAIC_ENDINGS: tuple[str, ...] = ("eth", "est", "ous", "ium", "ion", "ate", "ism", "ist")
_POSITIVE_VERDICTS: frozenset[str] = frozenset({"liked", "shortlisted", "locked"})


@dataclass(frozen=True)
class ModelDiagnostics:
    status: str
    review_count: int
    positive_count: int
    negative_count: int
    baseline_accuracy: float | None
    calibrated_accuracy: float | None
    top_sources: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "review_count": self.review_count,
            "positive_count": self.positive_count,
            "negative_count": self.negative_count,
            "baseline_accuracy": self.baseline_accuracy,
            "calibrated_accuracy": self.calibrated_accuracy,
            "top_sources": self.top_sources,
        }


class OnlineTasteModel:
    """History-validated online calibrator over human_reviews and reason_tags."""

    def __init__(
        self,
        reviews: Sequence[dict[str, Any]],
        candidate_meta: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self._reviews = list(reviews)
        self._meta = candidate_meta or {}
        self.positives: list[str] = []
        self.negatives: list[str] = []
        self.reason_counts: Counter[str] = Counter()
        self.pos_suffix3: Counter[str] = Counter()
        self.neg_suffix3: Counter[str] = Counter()
        self.pos_suffix2: Counter[str] = Counter()
        self.neg_suffix2: Counter[str] = Counter()
        self.pos_prefix2: Counter[str] = Counter()
        self.neg_prefix2: Counter[str] = Counter()
        self.pos_lengths: list[int] = []
        self.neg_lengths: list[int] = []
        self.pos_syllables: Counter[int] = Counter()
        self.neg_syllables: Counter[int] = Counter()
        self.gen_pos: Counter[str] = Counter()
        self.gen_neg: Counter[str] = Counter()
        self.close_collision_negatives: list[str] = []
        self.active: bool = False
        self.diagnostics: ModelDiagnostics = ModelDiagnostics(
            status="baseline",
            review_count=0,
            positive_count=0,
            negative_count=0,
            baseline_accuracy=None,
            calibrated_accuracy=None,
            top_sources=[],
        )
        self._fit()

    def _fit(self) -> None:
        for rev in self._reviews:
            norm = str(rev.get("normalized_name") or rev.get("name") or "").strip().lower()
            if not norm:
                continue
            verdict = str(rev.get("verdict") or "").strip().lower()
            tags = [
                str(t).strip().lower() for t in (rev.get("reason_tags") or []) if str(t).strip()
            ]
            meta = self._meta.get(norm, {})
            gen = str(meta.get("generator_name") or "").strip()
            syl = estimate_syllables(norm)

            if verdict in _POSITIVE_VERDICTS:
                self.positives.append(norm)
                self.pos_lengths.append(len(norm))
                self.pos_syllables[syl] += 1
                if len(norm) >= 4:
                    self.pos_suffix3[norm[-3:]] += 1
                    self.pos_suffix2[norm[-2:]] += 1
                    self.pos_prefix2[norm[:2]] += 1
                if gen:
                    self.gen_pos[gen] += 1
            elif verdict == "rejected":
                self.negatives.append(norm)
                self.neg_lengths.append(len(norm))
                self.neg_syllables[syl] += 1
                if len(norm) >= 4:
                    self.neg_suffix3[norm[-3:]] += 1
                    self.neg_suffix2[norm[-2:]] += 1
                    self.neg_prefix2[norm[:2]] += 1
                if gen:
                    self.gen_neg[gen] += 1
                for tag in tags:
                    self.reason_counts[tag] += 1
                    if tag in ("sounds_like_other", "too_close_owned"):
                        self.close_collision_negatives.append(norm)

    def raw_adjustment(
        self,
        name: str,
        *,
        generator_name: str = "",
        exclude_self: bool = False,
    ) -> tuple[float, list[str]]:
        """Compute an additive calibration score adjustment in [-25, +25]."""
        norm = name.strip().lower()
        if not norm:
            return 0.0, []
        delta = 0.0
        reasons: list[str] = []

        pos_lens = [len(p) for p in self.positives if not (exclude_self and p == norm)]
        if pos_lens:
            avg_len = sum(pos_lens) / len(pos_lens)
            diff = abs(len(norm) - avg_len)
            if diff <= 1.0:
                delta += 4.0
                reasons.append("length_matches_likes")
            elif len(norm) > avg_len + 2.0:
                penalty = 3.5 + min(4.0, 1.5 * self.reason_counts.get("too_long", 0))
                delta -= penalty
                reasons.append("longer_than_likes")

        if self.reason_counts.get("too_long", 0) >= 1 and len(norm) >= 8:
            delta -= min(8.0, 2.5 * (len(norm) - 7))
            reasons.append("calibrated_length_penalty")

        if self.reason_counts.get("archaic", 0) >= 1 and norm.endswith(_ARCHAIC_ENDINGS):
            delta -= 6.0
            reasons.append("avoid_archaic_ending")

        syl = estimate_syllables(norm)
        pos_syl = self.pos_syllables.get(syl, 0) - (
            1 if exclude_self and norm in self.positives else 0
        )
        neg_syl = self.neg_syllables.get(syl, 0) - (
            1 if exclude_self and norm in self.negatives else 0
        )
        if pos_syl + neg_syl >= 3:
            ratio = (pos_syl + 1.0) / (pos_syl + neg_syl + 2.0)
            syl_shift = (ratio - 0.5) * 10.0
            if abs(syl_shift) >= 1.5:
                delta += syl_shift
                reasons.append(f"syllable_fit:{syl}")

        if len(norm) >= 4:
            s3 = norm[-3:]
            p3 = self.pos_suffix3.get(s3, 0) - (1 if exclude_self and norm in self.positives else 0)
            n3 = self.neg_suffix3.get(s3, 0) - (1 if exclude_self and norm in self.negatives else 0)
            if p3 > n3 and p3 >= 1:
                delta += min(6.0, 3.0 * (p3 - n3))
                reasons.append(f"liked_ending:-{s3}")
            elif n3 > p3 and n3 >= 1:
                delta -= min(8.0, 3.5 * (n3 - p3))
                reasons.append(f"rejected_ending:-{s3}")

            p2 = self.pos_prefix2.get(norm[:2], 0) - (
                1 if exclude_self and norm in self.positives else 0
            )
            n2 = self.neg_prefix2.get(norm[:2], 0) - (
                1 if exclude_self and norm in self.negatives else 0
            )
            if p2 >= 2 and p2 > n2:
                delta += 3.0
                reasons.append(f"liked_start:{norm[:2]}-")
            elif n2 >= 3 and n2 > p2 * 2:
                delta -= 4.0
                reasons.append(f"avoid_start:{norm[:2]}-")

        close_pool = [n for n in self.close_collision_negatives if not (exclude_self and n == norm)]
        if any(levenshtein(norm, other) <= 2 for other in close_pool):
            delta -= 10.0
            reasons.append("close_to_collision_reject")

        if generator_name:
            gp = self.gen_pos.get(generator_name, 0) - (
                1 if exclude_self and norm in self.positives else 0
            )
            gn = self.gen_neg.get(generator_name, 0) - (
                1 if exclude_self and norm in self.negatives else 0
            )
            if gp + gn >= 2:
                rate = (gp + 1.0) / (gp + gn + 2.0)
                gen_shift = (rate - 0.5) * 8.0
                if abs(gen_shift) >= 1.0:
                    delta += gen_shift
                    reasons.append(f"source_fit:{generator_name}")

        clamped = round(max(-25.0, min(25.0, delta)), 2)
        return clamped, reasons

    def adjustment(self, name: str, *, generator_name: str = "") -> tuple[float, list[str]]:
        if not self.active:
            return 0.0, []
        return self.raw_adjustment(name, generator_name=generator_name, exclude_self=False)

    def generator_weights(self) -> dict[str, float]:
        """Beta-smoothed preference weight per generator for continuous sweep prioritization."""
        names = set(self.gen_pos) | set(self.gen_neg)
        weights: dict[str, float] = {}
        for gen in sorted(names):
            p = self.gen_pos.get(gen, 0)
            n = self.gen_neg.get(gen, 0)
            weights[gen] = round((p + 1.0) / (p + n + 2.0), 4)
        return weights

    def validate_against_history(
        self,
        base_scores: dict[str, float],
    ) -> ModelDiagnostics:
        """Activate calibration only if leave-one-out pairwise accuracy >= baseline."""
        pos = [p for p in dict.fromkeys(self.positives) if p in base_scores]
        neg = [n for n in dict.fromkeys(self.negatives) if n in base_scores]
        top_sources = [
            {
                "generator": gen,
                "weight": w,
                "likes": self.gen_pos.get(gen, 0),
                "rejects": self.gen_neg.get(gen, 0),
            }
            for gen, w in sorted(
                self.generator_weights().items(), key=lambda kv: kv[1], reverse=True
            )[:6]
        ]
        if len(pos) < 1 or len(neg) < 1 or (len(pos) + len(neg)) < 4:
            self.active = False
            self.diagnostics = ModelDiagnostics(
                status="baseline",
                review_count=len(self._reviews),
                positive_count=len(self.positives),
                negative_count=len(self.negatives),
                baseline_accuracy=None,
                calibrated_accuracy=None,
                top_sources=top_sources,
            )
            return self.diagnostics

        def pairwise_auc(scores: dict[str, float]) -> float:
            wins = 0.0
            total = 0
            for p in pos:
                sp = scores[p]
                for n in neg:
                    sn = scores[n]
                    total += 1
                    if sp > sn:
                        wins += 1.0
                    elif sp == sn:
                        wins += 0.5
            return round(wins / total, 4) if total else 0.5

        base_acc = pairwise_auc(base_scores)
        cal_scores: dict[str, float] = {}
        for norm in (*pos, *neg):
            gen = str(self._meta.get(norm, {}).get("generator_name") or "")
            delta, _ = self.raw_adjustment(norm, generator_name=gen, exclude_self=True)
            cal_scores[norm] = max(0.0, min(100.0, base_scores[norm] + delta))
        cal_acc = pairwise_auc(cal_scores)

        self.active = cal_acc >= base_acc
        self.diagnostics = ModelDiagnostics(
            status="calibrated" if self.active else "baseline",
            review_count=len(self._reviews),
            positive_count=len(self.positives),
            negative_count=len(self.negatives),
            baseline_accuracy=base_acc,
            calibrated_accuracy=cal_acc,
            top_sources=top_sources,
        )
        return self.diagnostics
