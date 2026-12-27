"""Combinatorial root+affix, phoneme-overlap blend, and wildcard generator."""

from __future__ import annotations

import itertools
import string
from collections.abc import Iterator
from typing import Any

from naming_engine.lexicon import lemmas
from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile


def overlap_blend(left: str, right: str) -> str | None:
    max_overlap = min(len(left), len(right)) - 1
    for k in range(max_overlap, 0, -1):
        if left.endswith(right[:k]):
            return left + right[k:]
    return None


def _blend_pair(left: str, right: str) -> list[str]:
    overlap = overlap_blend(left, right)
    blends = [overlap] if overlap else []
    if len(left) >= 3 and len(right) >= 3:
        blends.append(left[:3] + right[-3:])
    return blends


def _expand_wildcard(pattern: str, max_items: int) -> Iterator[str]:
    alphabet_map = {
        "?": string.ascii_lowercase,
        "#": string.digits,
        "*": ("", "a", "e", "i", "o", "u", "s", "r", "n"),
    }
    slots = [alphabet_map.get(ch, (ch,)) for ch in pattern]
    for idx, combo in enumerate(itertools.product(*slots)):
        if idx >= max_items:
            return
        yield "".join(combo)


class CombinatorialPermuter:
    """Produces root+affix combinations, phoneme-overlap portmanteaus, and wildcard expansions."""

    name = "combinatorial_permuter"

    def generate(
        self,
        brief: dict[str, Any],
        profile: DomainProfile,
        budget: int,
    ) -> Iterator[CandidateSeed]:
        roots = [
            str(r).strip().lower()
            for r in (brief.get("roots") or brief.get("seeds") or [])
            if str(r).strip()
        ]
        prefixes = [str(p).strip().lower() for p in (brief.get("prefixes") or []) if str(p).strip()]
        suffixes = [str(s).strip().lower() for s in (brief.get("suffixes") or []) if str(s).strip()]
        wildcards = [
            str(w).strip().lower() for w in (brief.get("wildcards") or []) if str(w).strip()
        ]

        seen: set[str] = set()
        produced = 0

        for pattern in wildcards:
            for expanded in _expand_wildcard(pattern, max(1, budget - produced)):
                if expanded in seen:
                    continue
                seen.add(expanded)
                produced += 1
                yield CandidateSeed(
                    name=expanded,
                    generator_name=self.name,
                    generation_meta={"mode": "wildcard", "pattern": pattern, "relevance": 0.3},
                )
                if produced >= budget:
                    return

        for root in roots:
            for pre in prefixes:
                word = f"{pre}{root}"
                if word not in seen:
                    seen.add(word)
                    produced += 1
                    yield CandidateSeed(
                        name=word,
                        generator_name=self.name,
                        generation_meta={
                            "mode": "prefix",
                            "prefix": pre,
                            "root": root,
                            "relevance": 0.5,
                        },
                    )
                    if produced >= budget:
                        return
            for suf in suffixes:
                word = f"{root}{suf}"
                if word not in seen:
                    seen.add(word)
                    produced += 1
                    yield CandidateSeed(
                        name=word,
                        generator_name=self.name,
                        generation_meta={
                            "mode": "suffix",
                            "root": root,
                            "suffix": suf,
                            "relevance": 0.5,
                        },
                    )
                    if produced >= budget:
                        return

        for left, right in itertools.permutations(roots[:12], 2):
            for blended in _blend_pair(left, right):
                if blended in seen:
                    continue
                seen.add(blended)
                produced += 1
                yield CandidateSeed(
                    name=blended,
                    generator_name=self.name,
                    generation_meta={
                        "mode": "blend",
                        "left": left,
                        "right": right,
                        # A blend that happens to spell a real word means that word instead.
                        "relevance": 0.0 if blended in lemmas() else 0.4,
                    },
                )
                if produced >= budget:
                    return
