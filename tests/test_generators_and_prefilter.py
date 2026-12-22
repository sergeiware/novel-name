"""Tests for Stage 1 programmatic generators (AC1) and Stage 2 deterministic pre-filter (AC2)."""

from __future__ import annotations

from naming_engine.generators import run_generators
from naming_engine.models import CandidateSeed, TasteRule
from naming_engine.prefilter import prefilter_candidates
from naming_engine.profiles import load_profile


def test_programmatic_generators_emit_candidates_with_provenance() -> None:
    profile = load_profile("oss-package")
    brief = {
        "seeds": ["flock", "herd", "relay", "inbox"],
        "roots": ["git", "box", "mail", "post"],
        "prefixes": ["re"],
        "suffixes": ["ly"],
        "min_length": 3,
        "max_length": 6,
    }
    seeds = run_generators(["phonetic_synth", "combinatorial_permuter"], brief, profile, limit=80)
    assert len(seeds) >= 40
    assert all(s.generator_name in {"phonetic_synth", "combinatorial_permuter"} for s in seeds)
    assert all(isinstance(s.generation_meta, dict) for s in seeds)


def test_prefilter_enforces_history_posix_taste_rules_and_spelling() -> None:
    profile = load_profile("oss-package")
    raw = [
        CandidateSeed("flock", "phonetic_synth"),
        CandidateSeed("ai-box", "combinatorial_permuter"),
        CandidateSeed("rejectedname", "phonetic_synth"),
        CandidateSeed("artelier", "phonetic_synth"),
        CandidateSeed("blorpz", "combinatorial_permuter"),
        CandidateSeed("crisp", "phonetic_synth"),
        CandidateSeed("plumb", "phonetic_synth"),
    ]
    rules = [
        TasteRule("1", None, "global", "exclude", "exact", "artelier"),
        TasteRule("2", None, "global", "exclude", "suffix", "z"),
    ]
    outcome = prefilter_candidates(
        raw,
        profile,
        excluded_history={"rejectedname"},
        taste_rules=rules,
        suite_anchors={"enno", "tecta"},
    )
    kept_names = [seed.normalized_name for seed, _ in outcome.kept]
    assert "flock" not in kept_names
    assert "ai-box" not in kept_names
    assert "rejectedname" not in kept_names
    assert "artelier" not in kept_names
    assert "blorpz" not in kept_names
    assert "crisp" in kept_names
    assert "plumb" in kept_names
    assert outcome.dropped.get("posix_binary") == 1
    assert outcome.dropped.get("banned_prefix") == 1
    assert outcome.dropped.get("history") == 1
