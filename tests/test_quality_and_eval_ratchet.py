"""Regression coverage for creative generation and the public quality gate."""

import json
from collections import Counter

import pytest
from typer.testing import CliRunner

from naming_engine.cli import app
from naming_engine.generators import run_generators
from naming_engine.models import CandidateSeed
from naming_engine.prefilter import prefilter_candidates
from naming_engine.profiles import load_profile


@pytest.mark.parametrize(
    ("name", "flag"),
    [
        *((word, "tacky_ck_swap") for word in ("kanton", "korbel", "beakon", "kadence")),
        *((word, "tacky_double_drop") for word in ("latice", "comons", "hedle", "bobin", "geso")),
        ("zilver", "tacky_sz_or_ph_swap"),
        ("fonetic", "tacky_sz_or_ph_swap"),
        *(
            (word, "clunky_compound")
            for word in ("openwater", "waterfront", "shopfloor", "waystation", "curbstone")
        ),
        *((word, "tacky_suffix") for word in ("quillify", "mavorly", "virehq", "savorio")),
        ("xqztrk", "alien_gibberish"),
        ("ngalor", "alien_gibberish"),
        ("tector", "too_close_to_suite"),
    ],
)
def test_quality_cli_flags_failure_modes(name, flag):
    result = CliRunner().invoke(
        app, ["quality", "--name", name, "--suite", "other,Tecton", "--json"]
    )
    assert result.exit_code == 0, result.output
    (report,) = json.loads(result.output)
    assert flag in report["flags"]
    assert not report["passed"]
    if flag != "too_close_to_suite":
        assert report["anti_tackiness"] <= 0.2


def test_quality_cli_multiple_names_text_and_usage():
    cli = CliRunner()
    result = cli.invoke(app, ["quality", "--name", "Coral", "--name", "Kanton"])
    assert result.exit_code == 0
    assert "Coral" in result.output and "PASS" in result.output
    assert "Kanton" in result.output and "tacky_ck_swap" in result.output
    assert cli.invoke(app, ["quality"]).exit_code == 2


def test_quality_custom_lexicon_and_tone():
    # The library contract permits a supplied lexicon and tone independent of CLI defaults.
    from naming_engine.quality import score_candidate_quality

    report = score_candidate_quality("kelora", lexicon={"celora"})
    assert report.flags == ["tacky_ck_swap"]
    assert score_candidate_quality("kelora", lexicon=set()).passed
    for name, good, poor in [("melora", "organic_warm", "fast"), ("vezis", "fast", "grounded")]:
        assert (
            score_candidate_quality(name, tone_profile=good).phonosemantic_fit
            > score_candidate_quality(name, tone_profile=poor).phonosemantic_fit
        )


def test_profile_quality_gate_applies_to_candidates_from_any_generator():
    names = ["kanton", "latice", "shopfloor", "tector", "coral", "vigil"]
    seeds = [CandidateSeed(name, "external") for name in names]
    outcome = prefilter_candidates(seeds, load_profile("oss-creative"), suite_anchors={"tecton"})
    assert {seed.name for seed, _ in outcome.kept} == {"coral", "vigil"}
    assert outcome.dropped == {
        "tacky_ck_swap": 1,
        "tacky_double_drop": 1,
        "clunky_compound": 1,
        "too_close_to_suite": 1,
    }
    from naming_engine.quality import score_candidate_quality

    assert all(
        score == score_candidate_quality(seed.name, suite_anchors=["tecton"]).overall
        for seed, score in outcome.kept
    )


def test_coiner_methods_and_creative_riffer_default():
    from naming_engine.quality import estimate_syllables, score_candidate_quality

    profile = load_profile("oss-creative")
    frame = {
        "mechanism": "make separate streams audible in one room",
        "banned_surface_domains": ["BOTANY"],
        "banned_words": ["talus"],
        "max_per_domain": 4,
    }
    brief = {"seeds": ["canton", "lattice", "phaser"], "frame": frame}
    methods = {"phonosemantic_coinage", "morpheme_compression", "cross_linguistic_borrowing"}
    coiner = run_generators(["phonosemantic_coiner"], brief, profile, limit=100)
    assert {row.generation_meta["method"] for row in coiner} == methods
    assert all(5 <= len(row.name) <= 9 and 1 <= estimate_syllables(row.name) <= 2 for row in coiner)
    riff = run_generators(["creative_riffer"], brief, profile, limit=100)
    assert riff
    assert all(row.generation_meta["method"] != "phonetic_variant" for row in riff)
    for rows in (riff, coiner):
        assert max(Counter(row.generation_meta["domain"] for row in rows).values()) <= 4
        for row in rows:
            assert score_candidate_quality(row.name).passed
            assert "botany" not in (
                row.generation_meta["domain"],
                row.generation_meta.get("secondary_domain"),
            )
            assert row.name != "talus"
            assert frame["mechanism"] in row.generation_meta["reasoning"]
    assert coiner == run_generators(["phonosemantic_coiner"], brief, profile, limit=100)


def test_eval_suite_cli_runs_all_four_regression_cases():
    result = CliRunner().invoke(app, ["eval-suite"])
    assert result.exit_code == 0, result.output
    data = json.loads(result.output)
    assert data["passed"]
    cases = {case["id"]: case for case in data["cases"]}
    assert set(cases) == {
        "anti_tackiness_zero_slop",
        "held_out_taste_separation",
        "cross_domain_diversity",
        "reasoning_completeness",
        "pharma_suffix_and_slop_rejection",
        "hard_registry_availability_gate",
        "judge_exemplar_calibration",
    }
    assert all(case["passed"] for case in cases.values())
    taste = cases["held_out_taste_separation"]
    assert taste["pairwise_separation"] >= 0.9
    assert taste["positive_mean"] > taste["negative_mean"]
    assert not taste["missed_flags"]


def test_eval_suite_propagates_failed_case_to_process_status():
    from naming_engine.generators import _CUSTOM_GENERATORS

    class RegressedRiffer:
        name = "creative_riffer"

        def generate(self, brief, profile, budget):
            yield CandidateSeed("kanton", self.name, {"domain": "botany", "reasoning": "nice"})

    # Replace the generator at its plugin boundary, keeping each real case and CLI formatter.
    with pytest.MonkeyPatch.context() as patch:
        patch.setitem(_CUSTOM_GENERATORS, "creative_riffer", RegressedRiffer())
        result = CliRunner().invoke(app, ["eval-suite"])
    assert result.exit_code == 1, result.output
    data = json.loads(result.output)
    assert not data["passed"]
    assert {case["id"] for case in data["cases"] if not case["passed"]} == {
        "anti_tackiness_zero_slop",
        "cross_domain_diversity",
        "reasoning_completeness",
    }


def test_quality_rejects_adjectives_verbs_inflections_compounds_and_bad_substrings():
    from naming_engine.quality import assess_quality

    for bad_adj in ("candid", "crispy", "curt"):
        report = assess_quality(bad_adj)
        assert not report.passed, f"{bad_adj} should fail"
        assert "pure_adjective" in report.flags

    for bad_verb in ("abhor", "acquire", "acquit"):
        report = assess_quality(bad_verb)
        assert not report.passed, f"{bad_verb} should fail"
        assert "pure_verb" in report.flags

    for bad_compound in (
        "jumpbox",
        "eyeline",
        "reefgrid",
        "coremesh",
        "sunhub",
        "homebay",
        "greenway",
        "barroom",
        "yardarm",
        "gunboat",
        "fleabag",
    ):
        report = assess_quality(bad_compound)
        assert not report.passed, f"{bad_compound} should fail"
        assert "clunky_compound" in report.flags

    sextet = assess_quality("sextet")
    assert not sextet.passed
    assert "awkward_connotation" in sextet.flags

    for good_noun in ("coral", "plasmon", "bocce", "kestro", "ryokan", "osmos", "canton"):
        report = assess_quality(good_noun)
        assert report.passed, f"{good_noun} should pass, got flags={report.flags}"


def test_rejected_verified_candidate_is_excluded_from_rank(tmp_path):
    from naming_engine.pipeline import rank_project
    from naming_engine.storage.adapter import StorageAdapter

    store = StorageAdapter(f"sqlite:///{tmp_path / 'rank.db'}")
    store.init_db()
    proj = store.create_project("demo", "oss-creative", {"description": "test"})
    store.upsert_candidates(
        proj["id"],
        [(CandidateSeed("plasmon", "manual"), None), (CandidateSeed("kestro", "manual"), None)],
        stage_status="verified_clean",
    )
    store.record_review(proj["id"], "kestro", "rejected", feedback_note="nope")

    ranked = rank_project(store, "demo", limit=10)
    names = [c["name"] for c in ranked["candidates"]]
    assert "plasmon" in names
    assert "kestro" not in names


def test_run_pipeline_push_button_end_to_end(tmp_path):
    from naming_engine.pipeline import run_pipeline
    from naming_engine.storage.adapter import StorageAdapter

    store = StorageAdapter(f"sqlite:///{tmp_path / 'run.db'}")
    store.init_db()
    proj = store.create_project("demo", "oss-creative", {"description": "test"})
    store.upsert_candidates(
        proj["id"],
        [
            (CandidateSeed("plasmon", "manual"), None),
            (CandidateSeed("reefgrid", "manual"), None),
            (CandidateSeed("crispy", "manual"), None),
        ],
        stage_status="verified_clean",
    )
    result = run_pipeline(
        store,
        "demo",
        generate_limit=0,
        verify_limit=0,
        run_dictation=False,
        judge_limit=10,
        top=10,
    )
    names = [c["name"] for c in result["candidates"]]
    assert names == ["plasmon"]
    assert "re_evaluate" in result["stages"]
    assert "judge" in result["stages"]


def test_nonsense_cv_coinages_and_judge_rejects_excluded(tmp_path):
    from naming_engine.pipeline import rank_project
    from naming_engine.quality import assess_quality
    from naming_engine.storage.adapter import StorageAdapter

    for slop in ("gumam", "nubam", "nubar", "radok", "delur", "gelum", "gelun"):
        report = assess_quality(slop)
        assert not report.passed, f"{slop} should fail"
        assert "empty_cv_nonsense" in report.flags

    store = StorageAdapter(f"sqlite:///{tmp_path / 'judge.db'}")
    store.init_db()
    proj = store.create_project("demo", "oss-creative", {"description": "test"})
    store.upsert_candidates(
        proj["id"],
        [(CandidateSeed("plasmon", "manual"), None), (CandidateSeed("kestro", "manual"), None)],
        stage_status="verified_clean",
    )
    kestro = store.get_candidate_by_name(proj["id"], "kestro")
    assert kestro is not None
    store.record_evaluation(
        kestro["id"],
        "test-judge",
        30.0,
        {"passed": False},
        "Rejected by judge.",
    )
    ranked = rank_project(store, "demo", limit=10)
    assert [c["name"] for c in ranked["candidates"]] == ["plasmon"]
