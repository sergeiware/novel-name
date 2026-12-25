"""Open English WordNet semantic graph walker generator."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile
from naming_engine.relevance import related_words


class WordNetWalker:
    """Yields the words nearest the seeds by WordNet links and definitions, closest first."""

    name = "wordnet_walker"

    def generate(
        self,
        brief: dict[str, Any],
        profile: DomainProfile,
        budget: int,
    ) -> Iterator[CandidateSeed]:
        ties = related_words(brief)
        ordered = sorted(ties.items(), key=lambda item: (-item[1].score, item[0]))
        for word, tie in ordered[:budget]:
            yield CandidateSeed(
                name=word,
                generator_name=self.name,
                generation_meta={
                    "seed": tie.seeds[0],
                    "hop": tie.hop,
                    "relation": tie.relation,
                    "synset": tie.synset,
                    "definition": tie.definition,
                },
            )
