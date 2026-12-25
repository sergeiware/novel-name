"""What a person gets from `generate`: short, related, clean names, best first."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from naming_engine.cli import app
from naming_engine.storage.adapter import StorageAdapter

runner = CliRunner()

SEEDS = "rig,tether,keel,helm,tiller,trellis,frame,mast,rudder,yoke,harness,cradle,anchor,spine,hub"
UNRELATED = {
    *("canfield", "clothier", "costumed", "coursing"),
    *("creaking", "famished", "loathing", "shortage"),
}


def run(*args: str) -> dict[str, Any]:
    result = runner.invoke(app, list(args))
    assert result.exit_code == 0, result.output
    return json.loads(result.output)


def ranked_names(
    db: str, *, seeds: str, generators: str = "", limit: int = 1500, **brief: Any
) -> list[str]:
    """Run init and generate, then list names in the order `verify` would take them."""
    brief_file = Path(db.removeprefix("sqlite:///")).with_suffix(".json")
    brief_file.write_text(json.dumps(brief), encoding="utf-8")
    init = ["init", "-p", "demo", "--seeds", seeds, "--db", db]
    run(*init, *(["--brief-file", str(brief_file)] if brief else []))
    extra = ["--generators", generators] if generators else []
    run("generate", "-p", "demo", "-n", str(limit), "--db", db, *extra)
    store = StorageAdapter(db_url=db)
    project = store.get_project("demo")
    assert project
    return [c["name"] for c in store.list_candidates(project["id"])]


@pytest.fixture
def db(tmp_path: Path) -> str:
    return f"sqlite:///{tmp_path / 'names.db'}"


def test_seeded_brief_when_generated_then_top_names_are_short_and_related(db: str) -> None:
    names = ranked_names(db, seeds=f"{SEEDS},ward")

    top = names[:25]
    assert not UNRELATED & set(names)
    related = {"prow", "hull", "topmast", "wheel", "tackle", "hubcap", "stem", "vessel"}
    assert len(related & set(top)) >= 5, top
    assert sum(len(n) for n in top) / len(top) <= 7, top


def test_short_length_preference_when_raised_then_shorter_names_lead(tmp_path: Path) -> None:
    def average(label: str, ranking: dict[str, Any]) -> float:
        names = ranked_names(
            f"sqlite:///{tmp_path / label}.db", seeds=SEEDS, profile_overrides={"ranking": ranking}
        )
        assert any(len(n) > 8 for n in names), "length is a preference, not a cut-off"
        return sum(len(n) for n in names[:25]) / 25

    strong = average("strong", {"weights": {"length": 2.0}, "preferred_length": 4})
    off = average("off", {"weights": {"length": 0.0}})
    assert strong < off - 1


def test_inflected_words_when_generated_then_dropped_unless_the_profile_keeps_them(
    tmp_path: Path,
) -> None:
    seeds = "sail,sleep,jump,cloth,course,creak"
    wildcards = ["storms", "coursing", "creaking", "spring", "bed", "canvas", "harness"]
    wanted = {"spring", "bed", "canvas", "harness"}

    def kept(label: str, **overrides: Any) -> set[str]:
        db = f"sqlite:///{tmp_path / label}.db"
        generated = ranked_names(
            db,
            seeds=seeds,
            generators="combinatorial_permuter",
            wildcards=wildcards,
            prefilter_overrides=overrides,
        )
        return set(generated) & set(wildcards)

    assert kept("default") == wanted
    assert kept("loose", drop_inflected=False) == set(wildcards)


def test_offensive_and_negative_words_when_generated_then_never_kept(db: str) -> None:
    bad = ["whore", "coolie", "foreskin", "shitstorm", "loathe", "prison"]
    names = ranked_names(
        db,
        seeds="storm",
        generators="combinatorial_permuter",
        wildcards=[*bad, "canvas"],
        prefilter_overrides={"max_length": 12},
    )

    assert "canvas" in names
    assert not set(bad) & set(names)


def test_related_compounds_when_longer_than_the_word_limit_then_still_surface(db: str) -> None:
    names = ranked_names(db, seeds="paddle,barn,wheel,storm")

    assert {"paddlewheel", "barnstorm"} <= set(names[:10])


def test_accidental_compound_when_it_starts_with_a_seed_then_not_treated_as_related(
    db: str,
) -> None:
    assert "rigidly" not in ranked_names(db, seeds=SEEDS)


def test_no_seeds_when_generated_then_names_still_come_back_ranked(db: str) -> None:
    names = ranked_names(db, seeds="", generators="phonetic_synth", limit=200)

    assert len(names) > 50
    assert not {"creaking", "loathing"} & set(names)


def test_startup_profile_when_seeded_then_coinages_rank_after_related_words(db: str) -> None:
    run("init", "-p", "co", "--profile", "startup-company", "--seeds", SEEDS, "--db", db)
    run("generate", "-p", "co", "--generators", "phonetic_synth", "-n", "4000", "--db", db)
    store = StorageAdapter(db_url=db)
    project = store.get_project("co")
    assert project
    rows = store.list_candidates(project["id"])

    coined = [i for i, r in enumerate(rows) if r["generation_meta"]["source"] == "cvcv_synth"]
    related = [i for i, r in enumerate(rows) if r["relevance"] >= 0.15]
    assert coined and related
    assert max(related) < min(coined)


@pytest.mark.parametrize("profile", ["startup-company", "product-feature", "book-creative"])
def test_nested_generator_profiles_when_loaded_then_every_generator_exists(profile: str) -> None:
    from naming_engine.generators import list_generators
    from naming_engine.profiles import load_profile

    assert set(load_profile(profile).generators) <= set(list_generators())


def test_missing_wordnet_when_generating_then_the_command_fails_with_the_fix(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from naming_engine import lexicon

    def offline(*_: Any, **__: Any) -> None:
        raise ConnectionError("offline")

    run("init", "-p", "demo", "--seeds", "wharf", "--db", db)
    lexicon.english.cache_clear()
    monkeypatch.setattr(lexicon.wn, "lexicons", lambda: [])
    monkeypatch.setattr(lexicon.wn, "download", offline)

    result = runner.invoke(app, ["generate", "-p", "demo", "--db", db])

    lexicon.english.cache_clear()
    assert result.exit_code == 1
    assert "python -m wn download oewn:2024" in result.output
