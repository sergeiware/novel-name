"""Stage 1 programmatic candidate generators (zero LLM tokens) with plugin discovery."""

from __future__ import annotations

from collections.abc import Iterator
from importlib.metadata import entry_points
from typing import Any, Protocol

from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile


class GeneratorPlugin(Protocol):
    """Yields candidates. A generator with its own evidence that a name fits the seeds puts a
    0 to 1 "relevance" in generation_meta; other names are judged on their WordNet ties.
    """

    name: str

    def generate(
        self,
        brief: dict[str, Any],
        profile: DomainProfile,
        budget: int,
    ) -> Iterator[CandidateSeed]: ...


_CUSTOM_GENERATORS: dict[str, GeneratorPlugin] = {}


def register_generator(plugin: GeneratorPlugin) -> None:
    """Register a custom generator plugin at runtime."""
    _CUSTOM_GENERATORS[plugin.name] = plugin


def list_generators() -> dict[str, GeneratorPlugin]:
    from naming_engine.generators.brand_synth import BrandCorpusSynth
    from naming_engine.generators.combinatorial_permuter import CombinatorialPermuter
    from naming_engine.generators.compound_miner import CompoundMiner
    from naming_engine.generators.creative_riffer import CreativeRiffer
    from naming_engine.generators.datamuse_expander import DatamuseExpander
    from naming_engine.generators.lexicon_miner import LexiconMiner
    from naming_engine.generators.phonetic_synth import PhoneticSynth
    from naming_engine.generators.phonosemantic_coiner import PhonosemanticCoiner
    from naming_engine.generators.wikidata_miner import WikidataWorldMiner
    from naming_engine.generators.wikipedia_miner import WikipediaDomainMiner
    from naming_engine.generators.wiktionary_miner import WiktionaryEtymologyMiner
    from naming_engine.generators.wordnet_walker import WordNetWalker

    registry: dict[str, GeneratorPlugin] = {
        "lexicon_miner": LexiconMiner(),
        "brand_synth": BrandCorpusSynth(),
        "wikidata_miner": WikidataWorldMiner(),
        "wordnet_walker": WordNetWalker(),
        "compound_miner": CompoundMiner(),
        "creative_riffer": CreativeRiffer(),
        "phonosemantic_coiner": PhonosemanticCoiner(),
        "phonetic_synth": PhoneticSynth(),
        "combinatorial_permuter": CombinatorialPermuter(),
        "datamuse_expander": DatamuseExpander(),
        "wikipedia_miner": WikipediaDomainMiner(),
        "wiktionary_miner": WiktionaryEtymologyMiner(),
    }
    for ep in entry_points(group="naming_engine.generators"):
        try:
            loaded = ep.load()
            instance = loaded() if isinstance(loaded, type) else loaded
            registry[getattr(instance, "name", ep.name)] = instance
        except Exception:
            continue
    registry.update(_CUSTOM_GENERATORS)
    return registry


def get_generator(name: str) -> GeneratorPlugin:
    registry = list_generators()
    if name not in registry:
        known = ", ".join(sorted(registry))
        raise KeyError(f"Unknown generator {name!r}. Available: {known}")
    return registry[name]


def run_generators(
    generator_names: list[str],
    brief: dict[str, Any],
    profile: DomainProfile,
    limit: int,
) -> list[CandidateSeed]:
    if not generator_names or limit <= 0:
        return []
    per_gen = max(1, limit // len(generator_names))
    remainder = limit - per_gen * len(generator_names)
    seen: set[str] = set()
    results: list[CandidateSeed] = []
    for idx, gen_name in enumerate(generator_names):
        plugin = get_generator(gen_name)
        budget = per_gen + (1 if idx < remainder else 0)
        count = 0
        for seed in plugin.generate(brief, profile, budget=budget * 2):
            norm = seed.normalized_name
            if not norm or norm in seen:
                continue
            seen.add(norm)
            results.append(seed)
            count += 1
            if count >= budget or len(results) >= limit:
                break
        if len(results) >= limit:
            break
    return results
