"""Closed compounds, such as "paddlewheel", whose parts or meaning relate to the seeds."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from naming_engine.lexicon import compound_parts
from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile
from naming_engine.relevance import related_words


class CompoundMiner:
    """Yields real dictionary compounds, since nearly all short single words are taken."""

    name = "compound_miner"

    def generate(
        self,
        brief: dict[str, Any],
        profile: DomainProfile,
        budget: int,
    ) -> Iterator[CandidateSeed]:
        ties = related_words(brief)
        produced = 0
        for word, tie in sorted(ties.items(), key=lambda item: (-item[1].score, item[0])):
            if produced >= budget:
                return
            parts = compound_parts(word)
            if parts is None:
                continue
            produced += 1
            yield CandidateSeed(
                name=word,
                generator_name=self.name,
                generation_meta={
                    "parts": list(parts),
                    "seed": tie.seeds[0],
                    "synset": tie.synset,
                    "definition": tie.definition,
                },
            )
