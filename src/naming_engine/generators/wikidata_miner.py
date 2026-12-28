"""Wikidata world-culture noun miner across brands, winds, minerals, games, stars, and dishes."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from naming_engine.generators.brand_corpus import (
    WIKIDATA_CATEGORIES,
    fetch_wikidata_category,
)
from naming_engine.generators.creative_frame import round_robin
from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile
from naming_engine.quality import estimate_syllables, score_candidate_quality


class WikidataWorldMiner:
    """Pulls crisp 1-2 syllable real-world nouns from Wikidata across diverse cultural domains."""

    name = "wikidata_miner"

    def generate(
        self,
        brief: dict[str, Any],
        profile: DomainProfile,
        budget: int,
    ) -> Iterator[CandidateSeed]:
        if budget <= 0:
            return
        pf = profile.prefilter
        min_len = max(4, int(pf.get("min_length", 4)))
        max_len = min(9, int(pf.get("max_length", 9)))
        max_syl = min(profile.max_syllables, int(pf.get("max_syllables", profile.max_syllables)))
        frame = brief.get("frame") or {}
        tone = str(frame.get("tone_profile", "organic_grounded"))
        requested = frame.get("wikidata_categories") or list(WIKIDATA_CATEGORIES.keys())

        per_cat_streams: list[Iterator[tuple[str, str, str]]] = []
        for cat in requested:
            if cat not in WIKIDATA_CATEGORIES:
                continue
            _, desc = WIKIDATA_CATEGORIES[cat]
            words = fetch_wikidata_category(cat, limit=250)
            if words:
                per_cat_streams.append((cat, desc, w) for w in words)

        if not per_cat_streams:
            return

        seen: set[str] = set()
        yielded = 0
        for cat, desc, word in round_robin(per_cat_streams):
            if yielded >= budget:
                return
            if word in seen or not (min_len <= len(word) <= max_len):
                continue
            if estimate_syllables(word) > max_syl:
                continue
            if not score_candidate_quality(word, tone_profile=tone, max_syllables=max_syl).passed:
                continue
            seen.add(word)
            yielded += 1
            yield CandidateSeed(
                name=word,
                generator_name=self.name,
                generation_meta={
                    "source": "wikidata",
                    "domain": cat,
                    "reasoning": f"Real-world {desc} from Wikidata ({cat} domain).",
                },
            )
