"""Open English WordNet semantic graph walker generator."""

from __future__ import annotations

from collections import deque
from collections.abc import Iterator
from typing import Any

import wn

from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile

DEFAULT_LEXICON = "oewn:2024"


def ensure_wordnet(lexicon: str = DEFAULT_LEXICON) -> bool:
    if wn.lexicons():
        return True
    try:
        wn.download(lexicon)
        return bool(wn.lexicons())
    except Exception:
        return False


class WordNetWalker:
    """Walks WordNet synonyms, hypernyms, hyponyms, meronyms, and sister terms."""

    name = "wordnet_walker"

    def generate(
        self,
        brief: dict[str, Any],
        profile: DomainProfile,
        budget: int,
    ) -> Iterator[CandidateSeed]:
        seeds = [str(s).strip().lower() for s in (brief.get("seeds") or []) if str(s).strip()]
        if not seeds or not ensure_wordnet():
            return
        max_hops = int(brief.get("wordnet_hops", 2))
        emitted: set[str] = set()
        visited_synsets: set[str] = set()
        queue: deque[tuple[Any, str, int, str]] = deque()

        for seed_word in seeds:
            for syn in wn.synsets(seed_word):
                if syn.id not in visited_synsets:
                    visited_synsets.add(syn.id)
                    queue.append((syn, seed_word, 0, "seed"))

        produced = 0
        while queue and produced < budget:
            syn, origin_seed, hop, relation = queue.popleft()
            defn = ""
            try:
                defn = syn.definition() or ""
            except Exception:
                defn = ""
            for lemma in syn.lemmas():
                raw = lemma.strip()
                if not raw or not raw.islower():
                    continue
                word = raw
                if " " in word or "_" in word or "-" in word or not word.isalpha():
                    continue
                if word in emitted:
                    continue
                emitted.add(word)
                produced += 1
                yield CandidateSeed(
                    name=word,
                    generator_name=self.name,
                    generation_meta={
                        "seed": origin_seed,
                        "hop": hop,
                        "relation": relation,
                        "synset": syn.id,
                        "definition": defn[:160],
                    },
                )
                if produced >= budget:
                    return

            if hop >= max_hops:
                continue

            neighbors: list[tuple[Any, str]] = []
            for rel_name, fn in (
                ("hypernym", syn.hypernyms),
                ("hyponym", syn.hyponyms),
                ("meronym", syn.meronyms),
                ("holonym", syn.holonyms),
            ):
                try:
                    for target in fn():
                        neighbors.append((target, rel_name))
                except Exception:
                    continue
            if hop == 0:
                try:
                    for hyper in syn.hypernyms():
                        for sister in hyper.hyponyms():
                            neighbors.append((sister, "coordinate"))
                except Exception:
                    continue

            for target, rel_name in neighbors:
                if target.id not in visited_synsets:
                    visited_synsets.add(target.id)
                    queue.append((target, origin_seed, hop + 1, rel_name))
