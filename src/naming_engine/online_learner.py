"""Online taste calibration, learned shape bars, source weighting, and holdout validation."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

from naming_engine.quality import estimate_syllables, levenshtein


@lru_cache(maxsize=4096)
def _is_wordnet_entry(word: str) -> bool:
    """Return True if word has an entry in English WordNet (cached; graceful fallback)."""
    try:
        from naming_engine.lexicon import english

        return bool(english().synsets(word))
    except Exception:
        return False


REASON_TAG_CHOICES: tuple[tuple[str, str], ...] = (
    ("too_long", "too long"),
    ("archaic", "archaic"),
    ("sounds_like_other", "sounds like another word"),
    ("too_close_owned", "too close to an owned name"),
    ("wrong_feel", "wrong feel"),
)
VALID_REASON_TAGS: frozenset[str] = frozenset(key for key, _ in REASON_TAG_CHOICES)

_ARCHAIC_ENDINGS: tuple[str, ...] = (
    "eth",
    "est",
    "ous",
    "ium",
    "ion",
    "ate",
    "ism",
    "ist",
    "ary",
    "ory",
    "ity",
    "ment",
    "tion",
    "ance",
    "ence",
    "chy",
    "rgy",
    "oid",
    "ule",
)
POSITIVE_VERDICTS: frozenset[str] = frozenset(
    {"liked", "like", "shortlisted", "shortlist", "locked", "maybe"}
)
NEGATIVE_VERDICTS: frozenset[str] = frozenset({"rejected", "reject"})


def _char_bigrams(word: str) -> list[str]:
    padded = f"^{word}$"
    return [padded[i : i + 2] for i in range(len(padded) - 1)]


@dataclass(frozen=True)
class ModelDiagnostics:
    status: str
    review_count: int
    positive_count: int
    negative_count: int
    baseline_accuracy: float | None
    calibrated_accuracy: float | None
    learned_max_length: int | None = None
    learned_max_syllables: int | None = None
    top_sources: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "status": self.status,
            "review_count": self.review_count,
            "positive_count": self.positive_count,
            "negative_count": self.negative_count,
            "baseline_accuracy": self.baseline_accuracy,
            "calibrated_accuracy": self.calibrated_accuracy,
            "learned_max_length": self.learned_max_length,
            "learned_max_syllables": self.learned_max_syllables,
            "top_sources": self.top_sources,
        }


class OnlineTasteModel:
    """History-validated online calibrator over human_reviews, shape bars, and reason_tags."""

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
        self.pos_bigrams: Counter[str] = Counter()
        self.neg_bigrams: Counter[str] = Counter()
        self.pos_lengths: list[int] = []
        self.neg_lengths: list[int] = []
        self.pos_syllables: Counter[int] = Counter()
        self.neg_syllables: Counter[int] = Counter()
        self.pos_wn_count: int = 0
        self.neg_wn_count: int = 0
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
        )
        self._fit()

    def _fit(self) -> None:
        seen_pos: set[str] = set()
        seen_neg: set[str] = set()
        for rev in self._reviews:
            norm = str(rev.get("normalized_name") or rev.get("name") or "").strip().lower()
            if not norm or "-" in norm:
                continue
            verdict = str(rev.get("verdict") or "").strip().lower()
            tags = [
                str(t).strip().lower() for t in (rev.get("reason_tags") or []) if str(t).strip()
            ]
            meta = self._meta.get(norm, {})
            gen = str(rev.get("generator_name") or meta.get("generator_name") or "").strip()
            syl = estimate_syllables(norm)

            if verdict in POSITIVE_VERDICTS and norm not in seen_pos:
                seen_pos.add(norm)
                self.positives.append(norm)
                self.pos_lengths.append(len(norm))
                self.pos_syllables[syl] += 1
                if _is_wordnet_entry(norm):
                    self.pos_wn_count += 1
                for bg in _char_bigrams(norm):
                    self.pos_bigrams[bg] += 1
                if len(norm) >= 4:
                    self.pos_suffix3[norm[-3:]] += 1
                    self.pos_suffix2[norm[-2:]] += 1
                    self.pos_prefix2[norm[:2]] += 1
                if gen:
                    self.gen_pos[gen] += 1
            elif verdict in NEGATIVE_VERDICTS and norm not in seen_neg and norm not in seen_pos:
                seen_neg.add(norm)
                self.negatives.append(norm)
                self.neg_lengths.append(len(norm))
                self.neg_syllables[syl] += 1
                if _is_wordnet_entry(norm):
                    self.neg_wn_count += 1
                for bg in _char_bigrams(norm):
                    self.neg_bigrams[bg] += 1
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

    def _learned_shape_bars(self, *, exclude_name: str | None = None) -> tuple[int, int, float]:
        pos_lens = sorted(len(p) for p in self.positives if p != exclude_name)
        pos_syls = sorted(estimate_syllables(p) for p in self.positives if p != exclude_name)
        if not pos_lens:
            return 7, 2, 5.5
        p90_idx = min(len(pos_lens) - 1, int(len(pos_lens) * 0.9))
        max_len = max(5, min(7, pos_lens[p90_idx]))
        max_syl = max(1, min(2, pos_syls[min(len(pos_syls) - 1, int(len(pos_syls) * 0.9))]))
        mean_len = sum(pos_lens) / len(pos_lens)
        return max_len, max_syl, mean_len

    def raw_adjustment(
        self,
        name: str,
        *,
        generator_name: str = "",
        exclude_self: bool = False,
    ) -> tuple[float, list[str]]:
        """Compute an additive calibration score adjustment in [-35, +35]."""
        norm = name.strip().lower()
        if not norm:
            return 0.0, []
        delta = 0.0
        reasons: list[str] = []
        excluded = norm if exclude_self else None
        is_self_pos = exclude_self and norm in self.positives
        is_self_neg = exclude_self and norm in self.negatives

        max_len, max_syl, mean_len = self._learned_shape_bars(exclude_name=excluded)
        if 4 <= len(norm) <= max_len:
            delta += max(0.0, 6.0 - abs(len(norm) - mean_len) * 1.2)
            reasons.append("matches_learned_length_bar")
        elif len(norm) > max_len:
            over = len(norm) - max_len
            too_long_boost = 1.5 if self.reason_counts.get("too_long", 0) >= 1 else 0.0
            delta -= min(18.0, over * (5.0 + too_long_boost))
            reasons.append(f"exceeds_length_bar:{max_len}")
        else:
            delta -= 6.0
            reasons.append("below_min_length")

        syl = estimate_syllables(norm)
        if syl <= max_syl:
            delta += 4.0
            reasons.append("matches_syllable_bar")
        else:
            delta -= min(14.0, (syl - max_syl) * 8.0)
            reasons.append(f"exceeds_syllable_bar:{max_syl}")

        if norm.endswith(_ARCHAIC_ENDINGS):
            delta -= 12.0 if self.reason_counts.get("archaic", 0) >= 1 else 8.0
            reasons.append("avoid_archaic_ending")

        in_wn = _is_wordnet_entry(norm)
        pos_total = len(self.positives) - (1 if is_self_pos else 0)
        neg_total = len(self.negatives) - (1 if is_self_neg else 0)
        if pos_total >= 3 and neg_total >= 5:
            p_wn = (self.pos_wn_count - (1 if is_self_pos and in_wn else 0)) / pos_total
            n_wn = (self.neg_wn_count - (1 if is_self_neg and in_wn else 0)) / neg_total
            if n_wn - p_wn >= 0.08:
                if in_wn:
                    delta -= 14.0
                    reasons.append("dictionary_register_penalty")
                else:
                    delta += 8.0
                    reasons.append("coined_register_fit")

        close_pool = [n for n in self.close_collision_negatives if n != excluded]
        if any(levenshtein(norm, other) <= 2 for other in close_pool):
            delta -= 10.0
            reasons.append("close_to_collision_reject")

        if generator_name:
            gp = self.gen_pos.get(generator_name, 0) - (1 if is_self_pos else 0)
            gn = self.gen_neg.get(generator_name, 0) - (1 if is_self_neg else 0)
            if gp + gn >= 2:
                rate = (gp + 1.0) / (gp + gn + 2.0)
                gen_shift = (rate - 0.5) * 8.0
                if abs(gen_shift) >= 1.0:
                    delta += gen_shift
                    reasons.append(f"source_fit:{generator_name}")

        clamped = round(max(-35.0, min(35.0, delta)), 2)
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
        max_len, max_syl, _ = self._learned_shape_bars()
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
                learned_max_length=max_len,
                learned_max_syllables=max_syl,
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
            learned_max_length=max_len,
            learned_max_syllables=max_syl,
            top_sources=top_sources,
        )
        return self.diagnostics
