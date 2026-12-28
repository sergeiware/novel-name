"""Industrial-scale multi-domain real-word noun miner using WordNet + CMUdict + local PyPI cache."""

from __future__ import annotations

import hashlib
import random
import re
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
)

# Suffixes that produce gerunds, abstract qualities, or adjective-like nouns in WordNet.
BANNED_NOUN_SUFFIXES: tuple[str, ...] = (
    "ing",
    "ness",
    "hood",
    "ish",
    "ous",
    "ment",
    "less",
    "ful",
    "ship",
    "ism",
    "ist",
)

# Definition terms that signal medical, vulgar, slang, drug, or political baggage.
BANNED_DEF_TERMS: tuple[str, ...] = (
    "disease",
    "infection",
    "inflamm",
    "marijuana",
    "cannabis",
    "kissing",
    "trade name",
    "trademark",
    "guerrilla",
    "genital",
    "vulgar",
    "slang",
    "parasite",
    "excrement",
    "urine",
    "fecal",
    "corpse",
    "tumor",
    "ulcer",
    "lesion",
    "skin",
    "ethnic",
    "indigenous",
    "drug",
    "narcotic",
    "alcohol",
    "pejorative",
    "derogatory",
    "offensive",
)

_TOKEN_RE = re.compile(r"[a-z]{3,}")


def _cmu_syllables(phones: list[str]) -> int:
    return sum(1 for p in phones if p and p[-1].isdigit())


def _phone_signature(phones: list[str]) -> tuple[str, ...]:
    return tuple(p.rstrip("012") for p in phones)


def _build_homophone_set(cmu: dict[str, list[list[str]]]) -> frozenset[str]:
    """Identify words that share an exact pronunciation with another CMU entry."""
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


def _brief_keywords(brief: dict[str, Any]) -> frozenset[str]:
    parts: list[str] = []
    for seed in brief.get("seeds") or []:
        parts.append(str(seed).lower())
    frame = brief.get("frame") or {}
    if isinstance(frame, dict):
        parts.append(str(frame.get("mechanism") or "").lower())
        for r in frame.get("roots") or []:
            parts.append(str(r).lower())
    tokens = set()
    for chunk in parts:
        tokens.update(_TOKEN_RE.findall(chunk))
    return frozenset(tokens)


class LexiconMiner:
    """Mines crisp 1-2 syllable, homophone-free real English nouns across WordNet domains.

    Filters out capitalized proper nouns / trade names, -ing gerunds, -ness/-hood abstractions,
    and medical/slang/vulgar definitions. Pre-filters O(1) against the local PyPI /simple/
    snapshot when present, and boosts definitions aligned with the project brief.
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
        keywords = _brief_keywords(brief)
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
            definition = synset.definition() or ""
            def_lower = definition.lower()
            if any(term in def_lower for term in BANNED_DEF_TERMS):
                continue
            def_tokens = set(_TOKEN_RE.findall(def_lower))
            overlap = len(def_tokens & keywords) if keywords else 0

            for lemma in synset.lemmas():
                # Reject capitalized WordNet lemmas (proper nouns, cities, drug trade names).
                if not lemma.islower() or not lemma.isalpha() or not lemma.isascii():
                    continue
                word = lemma
                if word in seen or not (min_len <= len(word) <= max_len):
                    continue
                seen.add(word)
                if word.endswith(BANNED_NOUN_SUFFIXES):
                    continue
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
                if not q.passed or q.overall < 0.88:
                    continue
                rank_score = q.overall + min(0.25, 0.08 * overlap)
                buckets.setdefault(lexname, []).append((rank_score, word, definition[:120]))

        seed_str = str(brief.get("frame") or brief.get("seeds") or "default")
        rng = random.Random(int(hashlib.sha256(seed_str.encode("utf-8")).hexdigest()[:8], 16))
        for items in buckets.values():
            items.sort(key=lambda t: (-round(t[0], 2), t[1]))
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
