"""Industrial-scale multi-domain real-word noun miner using WordNet + CMUdict + local PyPI cache."""

from __future__ import annotations

import hashlib
import random
from collections.abc import Iterator
from typing import Any

from naming_engine.index_snapshots import LocalRegistrySnapshots
from naming_engine.lexicon import (
    cmu_entries,
    compound_parts,
    english,
    is_inflected,
    is_pure_adjective,
    is_pure_verb,
)
from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile
from naming_engine.quality import score_candidate_quality

# WordNet lexicographer noun domains that yield evocative, crisp product names
# (excluding person names, body parts, diseases, and mundane food/animal clutter).
PREFERRED_LEXNAMES: tuple[str, ...] = (
    "noun.artifact",
    "noun.phenomenon",
    "noun.cognition",
    "noun.communication",
    "noun.group",
    "noun.location",
    "noun.object",
    "noun.process",
    "noun.shape",
    "noun.state",
    "noun.substance",
    "noun.time",
    "noun.plant",
    "noun.act",
)


def _cmu_syllables(phones: list[str]) -> int:
    return sum(1 for p in phones if p and p[-1].isdigit())


def _phone_signature(phones: list[str]) -> tuple[str, ...]:
    return tuple(p.rstrip("012") for p in phones)


def _build_homophone_set(cmu: dict[str, list[list[str]]]) -> frozenset[str]:
    """Identify words that share an exact pronunciation with another shorter/common CMU entry."""
    sig_to_words: dict[tuple[str, ...], list[str]] = {}
    for word, pron_list in cmu.items():
        if not word.isalpha() or not word.isascii():
            continue
        for phones in pron_list:
            sig = _phone_signature(phones)
            sig_to_words.setdefault(sig, []).append(word)
    homophones: set[str] = set()
    for words in sig_to_words.values():
        if len(words) > 1:
            homophones.update(words)
    return frozenset(homophones)


class LexiconMiner:
    """Mines crisp 1-2 syllable, homophone-free real English nouns across WordNet domains.

    When a fresh local PyPI /simple/ snapshot is present on disk, pre-filters O(1) locally
    so 100% of yielded candidates are already PyPI-free before Stage 3 verification runs.
    """

    name = "lexicon_miner"

    def generate(
        self,
        brief: dict[str, Any],
        profile: DomainProfile,
        budget: int,
    ) -> Iterator[CandidateSeed]:
        if budget <= 0:
            return
        cmu = cmu_entries()
        homophones = _build_homophone_set(cmu)
        snapshots = LocalRegistrySnapshots.load()
        min_len = max(4, int(profile.prefilter.get("min_length", 4)))
        max_len = min(8, int(profile.prefilter.get("max_length", 8)))
        max_syl = min(2, int(profile.max_syllables))

        buckets: dict[str, list[tuple[float, str, str]]] = {}
        seen: set[str] = set()
        wn_en = english()

        for synset in wn_en.synsets(pos="n"):
            raw_lex = getattr(synset, "lexfile", None)
            lexname = raw_lex() if callable(raw_lex) else (raw_lex or "noun.other")
            if lexname not in PREFERRED_LEXNAMES:
                continue
            definition = (synset.definition() or "")[:120]
            for lemma in synset.lemmas():
                word = lemma.lower()
                if (
                    word in seen
                    or not word.isalpha()
                    or not word.isascii()
                    or not (min_len <= len(word) <= max_len)
                ):
                    continue
                seen.add(word)
                if any(s != "homebrew" for s in snapshots.taken_surfaces(word)):
                    continue
                prons = cmu.get(word)
                if not prons:
                    continue
                if min(_cmu_syllables(p) for p in prons) > max_syl:
                    continue
                if word in homophones:
                    continue
                if (
                    is_inflected(word)
                    or is_pure_adjective(word)
                    or is_pure_verb(word)
                    or compound_parts(word) is not None
                ):
                    continue
                q = score_candidate_quality(word)
                if not q.passed or q.overall < 0.85:
                    continue
                buckets.setdefault(lexname, []).append((q.overall, word, definition))

        seed_str = str(brief.get("frame") or brief.get("seeds") or "default")
        rng = random.Random(int(hashlib.sha256(seed_str.encode("utf-8")).hexdigest()[:8], 16))
        for items in buckets.values():
            items.sort(key=lambda t: (-round(t[0], 2), t[1]))
            # Lightly shuffle within the top tier so repeated runs explore fresh space.
            top_slice = items[: max(60, budget)]
            rng.shuffle(top_slice)
            items[: len(top_slice)] = top_slice

        keys = sorted(buckets.keys())
        idx = 0
        yielded = 0
        while yielded < budget and keys:
            next_keys: list[str] = []
            for k in keys:
                bucket = buckets[k]
                if idx < len(bucket):
                    score, word, definition = bucket[idx]
                    yield CandidateSeed(
                        name=word,
                        generator_name=self.name,
                        generation_meta={
                            "source": "wordnet_cmu_lexicon",
                            "domain": k,
                            "meaning": definition,
                            "quality_score": round(score, 3),
                            "pypi_prefiltered": snapshots.pypi is not None,
                            "crates_prefiltered": snapshots.crates is not None,
                        },
                    )
                    yielded += 1
                    if yielded >= budget:
                        return
                    if idx + 1 < len(bucket):
                        next_keys.append(k)
            keys = next_keys
            idx += 1
