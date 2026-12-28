"""Exemplar-trained character 3-gram brand synthesizer and phonetic taste scorer."""

from __future__ import annotations

import math
import random
from collections import Counter, defaultdict
from collections.abc import Iterator
from functools import cache
from typing import Any

from naming_engine.generators.brand_corpus import combined_brand_corpus
from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile
from naming_engine.quality import estimate_syllables, score_candidate_quality

START = "^^"
END = "$"


@cache
def _trigram_model(corpus: tuple[str, ...]) -> tuple[dict[str, Counter[str]], dict[str, int]]:
    counts: dict[str, Counter[str]] = defaultdict(Counter)
    for word in corpus:
        padded = f"{START}{word}{END}"
        for idx in range(len(padded) - 2):
            ctx = padded[idx : idx + 2]
            nxt = padded[idx + 2]
            counts[ctx][nxt] += 1
    totals = {ctx: sum(counter.values()) for ctx, counter in counts.items()}
    return dict(counts), totals


def brand_phonetic_score(word: str, *, corpus: tuple[str, ...] | None = None) -> float:
    """Return a 0-1 phonotactic taste score against the cross-industry brand corpus."""
    clean = word.strip().lower()
    if not clean or not clean.isalpha():
        return 0.0
    active_corpus = corpus if corpus is not None else combined_brand_corpus()
    counts, totals = _trigram_model(active_corpus)
    padded = f"{START}{clean}{END}"
    vocab_size = 27
    log_prob = 0.0
    steps = len(padded) - 2
    for idx in range(steps):
        ctx = padded[idx : idx + 2]
        nxt = padded[idx + 2]
        c = counts.get(ctx, {}).get(nxt, 0)
        tot = totals.get(ctx, 0)
        prob = (c + 0.25) / (tot + 0.25 * vocab_size)
        log_prob += math.log(prob)
    avg_log_prob = log_prob / max(1, steps)
    # Typical real iconic brands score around -1.9 to -2.7; random soup scores < -3.4.
    normalized = (avg_log_prob + 3.6) / 1.8
    return round(min(1.0, max(0.0, normalized)), 4)


def _sample_candidate(
    rng: random.Random,
    counts: dict[str, Counter[str]],
    *,
    min_len: int,
    max_len: int,
) -> str | None:
    ctx = START
    chars: list[str] = []
    for _ in range(max_len + 2):
        dist = counts.get(ctx)
        if not dist:
            return None
        items = list(dist.items())
        letters = [k for k, _ in items]
        weights = [v for _, v in items]
        nxt = rng.choices(letters, weights=weights, k=1)[0]
        if nxt == END:
            word = "".join(chars)
            return word if min_len <= len(word) <= max_len else None
        chars.append(nxt)
        ctx = ctx[1] + nxt
    return None


class BrandCorpusSynth:
    """Synthesizes fresh brandable coinages trained on iconic cross-industry names."""

    name = "brand_synth"

    def generate(
        self,
        brief: dict[str, Any],
        profile: DomainProfile,
        budget: int,
    ) -> Iterator[CandidateSeed]:
        if budget <= 0:
            return
        corpus = combined_brand_corpus()
        corpus_set = set(corpus)
        counts, _ = _trigram_model(corpus)
        pf = profile.prefilter
        min_len = max(4, int(pf.get("min_length", 4)))
        max_len = min(8, int(pf.get("max_length", 8)))
        max_syl = min(profile.max_syllables, int(pf.get("max_syllables", profile.max_syllables)))
        frame = brief.get("frame") or {}
        tone = str(frame.get("tone_profile", "organic_grounded"))
        seed_val = int(brief.get("random_seed", 42))
        rng = random.Random(seed_val)

        seen: set[str] = set()
        yielded = 0
        attempts = max(budget * 25, 1000)
        for _ in range(attempts):
            if yielded >= budget:
                return
            word = _sample_candidate(rng, counts, min_len=min_len, max_len=max_len)
            if not word or word in seen or word in corpus_set:
                continue
            if estimate_syllables(word) > max_syl:
                continue
            q = score_candidate_quality(word, tone_profile=tone, max_syllables=max_syl)
            if not q.passed:
                continue
            taste = brand_phonetic_score(word, corpus=corpus)
            if taste < 0.45:
                continue
            seen.add(word)
            yielded += 1
            yield CandidateSeed(
                name=word,
                generator_name=self.name,
                generation_meta={
                    "source": "brand_corpus_trigram",
                    "domain": "cross_industry_brand",
                    "brand_phonetic_score": taste,
                    "reasoning": (
                        f"Brand-corpus 3-gram coinage (phonetic taste {taste:.2f}) "
                        f"modeled on {len(corpus)} iconic cross-industry names."
                    ),
                },
            )
