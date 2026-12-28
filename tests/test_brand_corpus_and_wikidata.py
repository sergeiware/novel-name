"""Tests for the cross-industry brand corpus synthesizer and Wikidata world miner."""

from __future__ import annotations

from naming_engine.generators import get_generator, list_generators
from naming_engine.generators.brand_corpus import CROSS_INDUSTRY_EXEMPLARS
from naming_engine.generators.brand_synth import brand_phonetic_score
from naming_engine.profiles import load_profile


def test_brand_synth_and_wikidata_miner_are_registered() -> None:
    gens = list_generators()
    assert "brand_synth" in gens
    assert "wikidata_miner" in gens


def test_brand_phonetic_score_prefers_iconic_brands_over_gibberish() -> None:
    good = [brand_phonetic_score(w) for w in ("plasmon", "kestro", "sonos", "leica", "turso")]
    bad = [brand_phonetic_score(w) for w in ("qxzwk", "vzgpf", "bxqjm")]
    assert min(good) > max(bad)


def test_brand_synth_generates_novel_quality_gated_candidates() -> None:
    gen = get_generator("brand_synth")
    profile = load_profile("web-ui")
    seeds = list(gen.generate({"description": "command board"}, profile, budget=25))
    assert len(seeds) >= 15
    corpus_set = set(CROSS_INDUSTRY_EXEMPLARS)
    for seed in seeds:
        assert seed.normalized_name not in corpus_set
        assert seed.generation_meta["brand_phonetic_score"] >= 0.45
        assert seed.generation_meta["reasoning"]
