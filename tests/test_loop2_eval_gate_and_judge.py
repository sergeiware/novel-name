"""End-to-end tests for Loop 2 gates, composite scoring, feedback, judge, and re-evaluate."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import inspect
from typer.testing import CliRunner

from naming_engine.cli import app
from naming_engine.dictation import DictationResult
from naming_engine.judge import (
    CallableJudge,
    JudgeDimensionScores,
    JudgeVerdict,
    build_judge_prompt,
    parse_llm_verdicts,
    register_judge_backend,
)
from naming_engine.models import CandidateSeed, CollisionResult
from naming_engine.profiles import available_profiles, load_profile
from naming_engine.quality import assess_quality
from naming_engine.ranking import score_candidate_composite
from naming_engine.review_doc import render_review_markdown
from naming_engine.storage.adapter import StorageAdapter

CLI_ENV = {"NO_COLOR": "1", "TERM": "dumb"}
runner = CliRunner()


def _invoke(*args: str):
    return runner.invoke(app, list(args), env=CLI_ENV)


def test_profiles_when_loaded_then_required_surfaces_and_max_syllables_match_spec() -> None:
    expected = {
        "oss-creative": (["pypi", "crates"], 2),
        "oss-package": (["pypi", "crates"], 2),
        "python-package": (["pypi"], 2),
        "web-ui": (["npm"], 2),
        "startup-company": ([], 3),
        "product-feature": ([], 3),
        "book-creative": ([], 4),
        "video-game": ([], 4),
    }
    for name in available_profiles():
        prof = load_profile(name)
        assert "homebrew" not in prof.required_surfaces
        assert (prof.required_surfaces, prof.max_syllables) == expected[name]


def test_registry_gate_when_required_surface_taken_then_disqualified() -> None:
    oss_prof = load_profile("oss-creative")
    web_prof = load_profile("web-ui")

    taken_oss = score_candidate_composite(
        "coral",
        collisions={
            "pypi": {"status": "taken"},
            "crates": {"status": "available"},
            "homebrew": {"status": "available"},
        },
        required_surfaces=oss_prof.required_surfaces,
        max_syllables=oss_prof.max_syllables,
    )
    assert not taken_oss.registry_gate_passed
    assert taken_oss.registry_gate == "FAIL"
    assert taken_oss.composite_score == 0.0
    assert taken_oss.disqualify_reasons == ["registry_taken:pypi"]

    taken_web = score_candidate_composite(
        "tecta",
        collisions={
            "npm": {"status": "active_collision"},
            "pypi": {"status": "available"},
            "homebrew": {"status": "available"},
        },
        required_surfaces=web_prof.required_surfaces,
        max_syllables=web_prof.max_syllables,
    )
    assert not taken_web.registry_gate_passed
    assert taken_web.composite_score == 0.0
    assert taken_web.disqualify_reasons == ["registry_taken:npm"]

    survivors = [
        {
            "name": "coral",
            "generation_meta": {"reasoning": "Layered structure."},
            "dictation": {"status": "passed", "heard": 20, "total": 20},
            "collisions": {
                "pypi": {"status": "taken"},
                "crates": {"status": "available"},
                "homebrew": {"status": "available"},
            },
        },
        {
            "name": "tecta",
            "generation_meta": {"reasoning": "Protective shell for context."},
            "dictation": {"status": "passed", "heard": 20, "total": 20},
            "collisions": {
                "pypi": {"status": "available"},
                "crates": {"status": "available"},
                "homebrew": {"status": "taken"},
            },
        },
    ]
    md_oss = render_review_markdown(
        {"slug": "backend-demo", "domain_profile": "oss-creative"},
        survivors,
        [],
        [],
        profile=oss_prof,
    )
    assert "`coral`" not in md_oss
    assert "`tecta`" in md_oss
    assert "| PyPI | crates.io | Brew | GitHub (graded) |" in md_oss
    assert "| npm |" not in md_oss
    assert "<owner>" not in md_oss and "namespace" not in md_oss.lower()

    md_with_disq = render_review_markdown(
        {"slug": "backend-demo", "domain_profile": "oss-creative"},
        survivors,
        [],
        [],
        profile=oss_prof,
        include_disqualified=True,
    )
    assert "`coral`" in md_with_disq and "`tecta`" in md_with_disq

    md_web = render_review_markdown(
        {"slug": "ui-demo", "domain_profile": "web-ui"},
        survivors,
        [],
        [],
        profile=web_prof,
    )
    assert "| npm | Brew | GitHub (graded) |" in md_web
    assert "| PyPI |" not in md_web and "| crates.io |" not in md_web


def test_assess_quality_when_loop2_exemplars_scored_then_rejects_slop_and_passes_anchors() -> None:
    rejected = (
        "verdan",
        "arborin",
        "arcant",
        "terral",
        "lithala",
        "lithor",
        "stratin",
        "ferral",
        "outcrop",
        "cupola",
        "overlook",
        "trace",
        "stack",
        "queue",
        "cache",
        "proxy",
        "parse",
        "token",
        "index",
        "query",
        "debug",
        "comical",
        "lashing",
        "steelworker",
        "barnstorm",
        "openwater",
        "townsquare",
        "shopfloor",
        "watchkeeper",
        "badod",
        "dogelu",
    )
    for word in rejected:
        report = assess_quality(word, max_syllables=2)
        assert not report.pass_gate, f"{word} should fail: {report}"
        assert report.overall <= 0.45, f"{word} score too high: {report}"

    for anchor in (
        "coral",
        "vigil",
        "canton",
        "lattice",
        "tecta",
        "togi",
        "flok",
        "strunk",
        "morpheme",
        "phoneme",
    ):
        report = assess_quality(anchor, max_syllables=2)
        assert report.pass_gate, f"{anchor} should pass: {report}"

    assert assess_quality("anthropic", max_syllables=3).pass_gate
    assert assess_quality("atrium", max_syllables=3).pass_gate
    assert not assess_quality("anthropic", max_syllables=2).pass_gate


def test_composite_scoring_when_dictation_and_feedback_vary_then_breakdown_reflects_rules() -> None:
    passed = score_candidate_composite(
        "tecta",
        dictation_info={"status": "passed", "heard": 20, "total": 20},
        reviews=[{"name": "coral", "verdict": "liked"}],
    )
    assert passed.dictation_score == 100.0
    assert passed.composite_score > 80.0

    safe_rep = score_candidate_composite(
        "tecta",
        dictation_info={
            "status": "failed",
            "heard": 5,
            "total": 20,
            "replacement_safe": True,
            "suggested_replacement": "tektah",
        },
    )
    assert safe_rep.dictation_score == 75.0
    assert safe_rep.composite_score > 0.0

    hard_fail = score_candidate_composite(
        "tecta",
        dictation_info={"status": "failed", "heard": 2, "total": 20, "replacement_safe": False},
    )
    assert hard_fail.dictation_score == 0.0
    assert hard_fail.composite_score == 0.0
    assert "dictation_common_word_collision" in hard_fail.disqualify_reasons

    # Suffix similarity to rejected exemplars penalizes feedback alignment
    penalized = score_candidate_composite(
        "marbin",
        reviews=[
            {"name": "arborin", "verdict": "rejected"},
            {"name": "stratin", "verdict": "rejected"},
        ],
    )
    assert penalized.feedback_alignment_score < 75.0


def test_feedback_history_cli_and_alembic_migration_roundtrip(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_file = tmp_path / "feedback_test.db"
    db_url = f"sqlite:///{db_file}"
    monkeypatch.setenv("NAMING_DB_URL", db_url)
    repo_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    store = StorageAdapter(db_url=db_url)
    assert "feedback_history" in set(inspect(store.engine).get_table_names())

    res_init = _invoke(
        "init", "-p", "demo", "--profile", "oss-creative", "-d", "CLI tool", "--db", db_url
    )
    assert res_init.exit_code == 0, res_init.output

    res_add = _invoke(
        "feedback",
        "add",
        "--project",
        "demo",
        "--text",
        "Stop offering pharma-sounding Latin suffixes.",
        "--session",
        "sess-1",
        "--client",
        "cli",
        "--source-ref",
        "review-doc-1",
        "--db",
        db_url,
    )
    assert res_add.exit_code == 0, res_add.output
    added = json.loads(res_add.output)
    assert added["verbatim_text"] == "Stop offering pharma-sounding Latin suffixes."
    assert added["session_id"] == "sess-1"
    assert added["target_scope"] == "project"

    res_list = _invoke("feedback", "list", "--project", "demo", "--json", "--db", db_url)
    assert res_list.exit_code == 0, res_list.output
    entries = json.loads(res_list.output)
    assert len(entries) == 1
    assert entries[0]["verbatim_text"] == "Stop offering pharma-sounding Latin suffixes."

    # Verify downgrade cleanly removes feedback_history
    command.downgrade(cfg, "0002_ranking_and_dictation")
    assert "feedback_history" not in set(inspect(store.engine).get_table_names())


def test_judge_prompt_pluggable_backend_and_cli_persistence(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'judge.db'}"
    res_init = _invoke(
        "init",
        "-p",
        "demo",
        "--profile",
        "oss-creative",
        "-d",
        "Modular developer harness",
        "--db",
        db_url,
    )
    assert res_init.exit_code == 0, res_init.output

    store = StorageAdapter(db_url=db_url)
    proj = store.get_project("demo")
    assert proj is not None
    store.add_feedback("Prefer crisp 1-2 syllable names; zero pharma slop.", project_id=proj["id"])
    store.record_review(proj["id"], "coral", "liked", feedback_note="crisp and natural")
    store.record_review(proj["id"], "arborin", "rejected", feedback_note="pharma drug vibe")
    store.upsert_candidates(
        proj["id"],
        [
            (CandidateSeed("tecta", "manual", {"reasoning": "Protective shell"}), 0.9),
            (CandidateSeed("lithor", "manual", {"reasoning": "Stone agent"}), 0.4),
        ],
        stage_status="verified_clean",
    )

    # 1. Default offline heuristic judge via CLI persists to agent_evaluations
    res_judge = _invoke("judge", "-p", "demo", "--json", "--db", db_url)
    assert res_judge.exit_code == 0, res_judge.output
    data = json.loads(res_judge.output)
    assert data["evaluated"] == 2
    by_name = {v["name"]: v for v in data["verdicts"]}
    assert by_name["tecta"]["passed"] is True
    assert by_name["lithor"]["passed"] is False
    assert by_name["tecta"]["composite_score"] > by_name["lithor"]["composite_score"]

    tecta_cand = store.get_candidate_by_name(proj["id"], "tecta")
    assert tecta_cand is not None
    rationales = store.get_candidate_rationales([tecta_cand["id"]])
    assert tecta_cand["id"] in rationales

    # 2. Pluggable custom callable judge backend + JSON parser
    captured_prompts: list[str] = []

    def fake_llm(prompt, candidates, context):
        del context
        captured_prompts.append(prompt)
        return [
            JudgeVerdict(
                name=c,
                passed=(c == "tecta"),
                composite_score=91.0 if c == "tecta" else 22.0,
                dimensions=JudgeDimensionScores(90.0, 92.0, 95.0, 87.0),
                rationale=f"Custom judge verdict for {c}.",
                model_id="mock-llm",
            )
            for c in candidates
        ]

    register_judge_backend("mock_llm", CallableJudge(fake_llm, model_id="mock-llm"))
    res_mock = _invoke("judge", "-p", "demo", "--backend", "mock_llm", "--json", "--db", db_url)
    assert res_mock.exit_code == 0, res_mock.output
    assert captured_prompts
    assert "Prefer crisp 1-2 syllable names; zero pharma slop." in captured_prompts[0]
    assert "coral (liked)" in captured_prompts[0]
    assert "arborin (rejected)" in captured_prompts[0]

    # 3. Verify structured LLM JSON parser
    raw_json = json.dumps(
        {
            "verdicts": [
                {
                    "name": "tecta",
                    "passed": True,
                    "evocativeness": 88,
                    "brand_craft": 90,
                    "naturalness": 94,
                    "context_fit": 92,
                    "flags": [],
                    "rationale": "Crisp and memorable.",
                }
            ]
        }
    )
    parsed = parse_llm_verdicts(f"```json\n{raw_json}\n```", ["tecta"], "test-model")
    assert len(parsed) == 1 and parsed[0].passed and parsed[0].composite_score > 90.0

    # Prompt builder smoke check
    prompt_text = build_judge_prompt(
        {"description": "Test"},
        load_profile("oss-creative"),
        ["tecta"],
    )
    assert "evocativeness" in prompt_text and "naturalness" in prompt_text


def test_reevaluate_and_rank_cli_when_stale_candidates_exist_then_disqualifies_and_demotes(
    tmp_path: Path,
) -> None:
    db_url = f"sqlite:///{tmp_path / 'reeval.db'}"
    res_init = _invoke("init", "-p", "demo", "--profile", "oss-creative", "--db", db_url)
    assert res_init.exit_code == 0, res_init.output

    store = StorageAdapter(db_url=db_url)
    proj = store.get_project("demo")
    assert proj is not None

    # Insert old candidates that were previously marked verified_clean before Loop 2 gates
    store.upsert_candidates(
        proj["id"],
        [
            (CandidateSeed("tecta", "manual"), 0.9),
            (CandidateSeed("coral", "manual"), 0.95),
            (CandidateSeed("arborin", "manual"), 0.92),
        ],
        stage_status="verified_clean",
    )
    now = datetime.now(UTC)
    exp = now + timedelta(days=7)
    store.put_cached_collisions(
        [
            CollisionResult("tecta", "pypi", "available", {}, checked_at=now, expires_at=exp),
            CollisionResult("tecta", "crates", "available", {}, checked_at=now, expires_at=exp),
            CollisionResult("coral", "pypi", "taken", {}, checked_at=now, expires_at=exp),
            CollisionResult("coral", "crates", "available", {}, checked_at=now, expires_at=exp),
            CollisionResult("coral", "homebrew", "available", {}, checked_at=now, expires_at=exp),
            CollisionResult("arborin", "pypi", "available", {}, checked_at=now, expires_at=exp),
            CollisionResult("arborin", "crates", "available", {}, checked_at=now, expires_at=exp),
        ]
    )
    tecta_row = store.get_candidate_by_name(proj["id"], "tecta")
    assert tecta_row is not None
    store.record_dictation(
        tecta_row["id"],
        DictationResult(name="tecta", status="passed", heard=20, total=20, pass_share=0.9),
    )

    # Run nn re-evaluate
    res_re = _invoke("re-evaluate", "-p", "demo", "--json", "--db", db_url)
    assert res_re.exit_code == 0, res_re.output
    summary = json.loads(res_re.output)
    assert summary["evaluated"] == 3
    assert summary["disqualified"] == 2
    assert summary["retained"] == 1
    assert summary["disqualified_names"] == ["arborin", "coral"]

    # Verify DB statuses were updated
    assert store.get_candidate_by_name(proj["id"], "coral")["stage_status"] == "disqualified"
    assert store.get_candidate_by_name(proj["id"], "arborin")["stage_status"] == "disqualified"
    assert store.get_candidate_by_name(proj["id"], "tecta")["stage_status"] == "verified_clean"

    # Run nn rank (excludes disqualified by default, includes when requested)
    res_rank = _invoke("rank", "-p", "demo", "--json", "--db", db_url)
    assert res_rank.exit_code == 0, res_rank.output
    ranked = json.loads(res_rank.output)
    assert [c["name"] for c in ranked["candidates"]] == ["tecta"]
    assert ranked["excluded_disqualified"] == 2

    res_rank_all = _invoke(
        "rank", "-p", "demo", "--include-disqualified", "--json", "--db", db_url
    )
    assert res_rank_all.exit_code == 0, res_rank_all.output
    all_ranked = {c["name"]: c for c in json.loads(res_rank_all.output)["candidates"]}
    assert all_ranked["coral"]["registry_gate"] == "FAIL"
    assert all_ranked["coral"]["composite_score"] == 0.0
    assert all_ranked["tecta"]["composite_score"] > 80.0
