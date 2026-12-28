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
