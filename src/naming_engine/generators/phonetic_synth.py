"""CMUdict phonetic & syllable scanner + optional CVC/CVCV coinage synthesizer."""

from __future__ import annotations

from collections.abc import Iterator
from functools import lru_cache
from typing import Any

import cmudict

from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile

CRISP_ONSETS = ("b", "c", "d", "f", "g", "k", "l", "m", "n", "p", "r", "s", "t", "v", "w", "z")
VOWELS = ("a", "e", "i", "o", "u")
CRISP_CODAS = ("k", "l", "m", "n", "p", "r", "s", "t", "d", "g")


@lru_cache(maxsize=1)
def cmu_entries() -> dict[str, list[list[str]]]:
    return cmudict.dict()


@lru_cache(maxsize=1)
def common_english_words() -> set[str]:
    """Lowercase common lemmas from WordNet, excluding capitalized proper nouns."""
    try:
        import wn

        if not wn.lexicons():
            return set()
        words: set[str] = set()
        for word in wn.words():
            lemma = word.lemma()
            if lemma.islower() and lemma.isalpha() and lemma.isascii():
                words.add(lemma)
        return words
    except Exception:
        return set()


def syllable_count(phones: list[str]) -> int:
    return sum(1 for p in phones if p and p[-1].isdigit())


def stress_pattern(phones: list[str]) -> str:
    return "".join(p[-1] for p in phones if p and p[-1].isdigit())


class PhoneticSynth:
    """Scans CMUdict by length/syllables/stress and synthesizes pronounceable coinages."""

    name = "phonetic_synth"

    def generate(
        self,
        brief: dict[str, Any],
        profile: DomainProfile,
        budget: int,
    ) -> Iterator[CandidateSeed]:
        pf = profile.prefilter
        min_len = int(brief.get("min_length", pf.get("min_length", 3)))
        max_len = int(brief.get("max_length", pf.get("max_length", 6)))
        min_syl = int(brief.get("min_syllables", pf.get("min_syllables", 1)))
        max_syl = int(brief.get("max_syllables", pf.get("max_syllables", 2)))
        target_stress = brief.get("stress_pattern")
        exclude_proper = bool(brief.get("exclude_proper_nouns", True))
        allow_coinages = bool(brief.get("allow_coinages", not pf.get("normal_spelling_only", True)))

        entries = cmu_entries()
        common = common_english_words() if exclude_proper else set()
        seed_chars = {
            ch for s in (brief.get("seeds") or []) for ch in str(s).lower() if ch.isalpha()
        }

        scored_words: list[tuple[int, str, int, str]] = []
        for word, prons in entries.items():
            if not word.isalpha() or not word.isascii():
                continue
            if common and word not in common:
                continue
            wlen = len(word)
            if wlen < min_len or wlen > max_len:
                continue
            phones = prons[0]
            syls = syllable_count(phones)
            if syls < min_syl or syls > max_syl:
                continue
            stress = stress_pattern(phones)
            if target_stress and stress != target_stress:
                continue
            overlap = sum(1 for ch in set(word) if ch in seed_chars)
            punch = 2 if word[0] in CRISP_ONSETS else 0
            brevity = max(0, 6 - wlen)
            scored_words.append((-(overlap + punch + brevity), word, syls, stress))

        scored_words.sort()
        produced = 0
        for _, word, syls, stress in scored_words:
            if produced >= budget:
                return
            produced += 1
            yield CandidateSeed(
                name=word,
                generator_name=self.name,
                generation_meta={
                    "source": "cmudict",
                    "syllables": syls,
                    "stress": stress,
                },
            )

        if allow_coinages and produced < budget:
            for c1 in CRISP_ONSETS:
                for v1 in VOWELS:
                    for c2 in CRISP_CODAS:
                        if c1 == c2:
                            continue
                        for v2 in VOWELS:
                            coin = f"{c1}{v1}{c2}{v2}"
                            if min_len <= len(coin) <= max_len:
                                produced += 1
                                yield CandidateSeed(
                                    name=coin,
                                    generator_name=self.name,
                                    generation_meta={
                                        "source": "cvcv_synth",
                                        "template": "CVCV",
                                    },
                                )
                                if produced >= budget:
                                    return
