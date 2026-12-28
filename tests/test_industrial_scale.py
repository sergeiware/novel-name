"""Tests for industrial-scale local snapshots, hard gates, resumable sweep, and receipts."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from typer.testing import CliRunner

from naming_engine.cli import app
from naming_engine.corpus import build_industrial_corpus
from naming_engine.dictation import DictationResult
from naming_engine.gates import (
    check_dictation_gate,
    check_frequency_gate,
    check_length_gate,
    check_owned_proximity_gate,
    evaluate_local_gates,
    load_owned_names,
)
from naming_engine.generators.lexicon_miner import LexiconMiner
from naming_engine.index_snapshots import (
    LocalRegistrySnapshots,
    write_crates_snapshot,
    write_homebrew_snapshot,
    write_pypi_snapshot,
)
from naming_engine.models import CandidateSeed, CollisionResult
from naming_engine.profiles import load_profile
from naming_engine.storage.adapter import StorageAdapter
from naming_engine.sweep import build_verified_survivors, run_industrial_sweep
from naming_engine.verifiers.crates import CratesVerifier
from naming_engine.verifiers.pypi import (
    PypiVerifier,
    default_pypi_cache_file,
    load_cached_pypi_index,
)


@pytest.mark.asyncio
async def test_pypi_bulk_index_caches_and_checks_without_per_name_calls(tmp_path: Path) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if str(request.url) == "https://pypi.org/simple/":
            return httpx.Response(
                200,
                json={
                    "projects": [
                        {"name": "Plasmon"},
                        {"name": "requests"},
                        {"name": "my_pkg"},
                    ]
                },
            )
        return httpx.Response(500)

    verifier = PypiVerifier(cache_dir=tmp_path)
    names = [
        "plasmon",
        "requests",
        "my-pkg",
        "freeone",
        "freetwo",
        "freethree",
        "freefour",
        "freefive",
        "freesix",
        "freeseven",
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        first = await verifier.check_batch(names, client, {"retry_base_delay": 0})
        second = await verifier.check_batch(names, client, {"retry_base_delay": 0})

    assert calls == ["https://pypi.org/simple/"]
    by_name = {r.normalized_name: r for r in first}
    assert by_name["plasmon"].status == "taken"
    assert by_name["requests"].status == "taken"
    assert by_name["my-pkg"].status == "taken"
    assert by_name["freeone"].status == "available"
    assert len(second) == len(names)
    cached = load_cached_pypi_index(tmp_path)
    assert cached is not None and "plasmon" in cached and "my-pkg" in cached


@pytest.mark.asyncio
async def test_crates_local_snapshot_avoids_network_calls(tmp_path: Path) -> None:
    write_crates_snapshot({"tokio", "serde_json"}, cache_dir=tmp_path)
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        return httpx.Response(500)

    verifier = CratesVerifier(cache_dir=tmp_path)
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await verifier.check_batch(["tokio", "serde-json", "cairn"], client, {})
    assert calls == []
    by_name = {r.normalized_name: r for r in res}
    assert by_name["tokio"].status == "taken"
    assert by_name["serde-json"].status == "taken"
    assert by_name["cairn"].status == "available"


def test_lexicon_miner_yields_crisp_multidomain_homophone_free_nouns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    cache_file = default_pypi_cache_file()
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text("anvil\nbeacon\n", encoding="utf-8")

    profile = load_profile("oss-creative")
    seeds = list(LexiconMiner().generate({"seeds": ["chassis"]}, profile, budget=60))
    assert len(seeds) == 60
    names = {s.normalized_name for s in seeds}
    assert "anvil" not in names
    assert "beacon" not in names
    assert "feldene" not in names
    assert "mange" not in names
    assert "hickey" not in names
    assert not any(n.endswith(("ing", "ness", "hood", "ous")) for n in names)
    assert all(4 <= len(n) <= 8 for n in names)
    domains = {s.generation_meta.get("domain") for s in seeds}
    assert len(domains) >= 5


def test_industrial_corpus_exceeds_50k_words() -> None:
    corpus = build_industrial_corpus()
    assert len(corpus) >= 50_000


def test_hard_gates_length_frequency_owned_phonetics_and_dictation(tmp_path: Path) -> None:
    assert check_length_gate("signifier") == [
        "length_too_long:9>7",
        "too_many_syllables:3>2",
    ]
    assert check_length_gate("cairn") == []

    freq = {"cairn": 12000, "anvil": 14000, "welkin": 49500}
    assert check_frequency_gate("cairn", frequency_ranks=freq, max_frequency_rank=35000) == []
    assert check_frequency_gate("welkin", frequency_ranks=freq, max_frequency_rank=35000) != []
    assert check_frequency_gate("quorum", frequency_ranks=freq, max_frequency_rank=35000) == []

    owned_file = tmp_path / "owned-names.txt"
    owned_file.write_text("# private local owned list\nvecta\nkrok\n", encoding="utf-8")
    owned = load_owned_names(owned_file)
    assert owned == ("vecta", "krok")
    assert any(
        "too_close_to_owned_spelling:vecta" in r for r in check_owned_proximity_gate("vetra", owned)
    )
    assert any(
        "too_close_to_owned_sound:krok" in r for r in check_owned_proximity_gate("crock", owned)
    )
    assert check_owned_proximity_gate("cairn", owned) == []

    gote_eval = evaluate_local_gates("gote")
    assert not gote_eval.passed
    assert any(r.startswith("phonetics_homophone_common_word:") for r in gote_eval.reasons)

    bad_dict = {
        "status": "failed",
        "heard": 0,
        "total": 6,
        "misheard": ["goat"],
        "replacement_safe": False,
    }
    assert check_dictation_gate(bad_dict) == ["dictation_common_word_collision:goat"]
    assert check_dictation_gate({"status": "passed", "heard": 6, "total": 6}) == []
    coined_dict = {
        "status": "failed",
        "heard": 2,
        "total": 4,
        "misheard": [
            {"said": "Open the tecta repo.", "heard": "Open the Tector repo."},
            {"said": "Restart tecta now.", "heard": "Restart Tector now."},
        ],
    }
    assert check_dictation_gate(coined_dict) == []
    common_collision_dict = {
        "status": "failed",
        "heard": 0,
        "total": 4,
        "misheard": [
            {"said": "Open the korn repo.", "heard": "Open the work repo."},
            {"said": "Restart korn now.", "heard": "Restart work now."},
        ],
    }
    assert check_dictation_gate(common_collision_dict) == ["dictation_common_word_collision:work"]

    from naming_engine.gates import check_taste_gate

    assert "taste_oid_suffix" in check_taste_gate("fluxoid")
    assert any(
        r.startswith("taste_trailing_vowel_on_word:")
        for r in check_taste_gate("cleara", frequency_ranks={"clear": 500})
    )
    assert any(
        r.startswith("taste_past_tense_ed:")
        for r in check_taste_gate("tempoed", frequency_ranks={"tempo": 8000})
    )


def test_meaning_fit_embedding_and_batched_judge_and_coined_corpus() -> None:
    from naming_engine.corpus import build_coined_candidates
    from naming_engine.meaning_fit import judge_meaning_batches, score_meaning_embeddings

    coined = build_coined_candidates(
        [("lattice", "ordered structure"), ("phonon", "vibrational quantum")],
        min_length=4,
        max_length=7,
    )
    assert coined and all(4 <= len(w) <= 7 and m for w, m in coined)

    scored = score_meaning_embeddings(
        [
            ("lattice", "an ordered structural framework"),
            ("pharma", "pharmaceutical drug industry"),
        ],
        brief_text="modular substrate chassis lattice alignment shared state",
        min_embedding_score=10.0,
    )
    by_name = {s.name: s for s in scored}
    assert by_name["lattice"].embedding_score > by_name["pharma"].embedding_score

    def fake_judge(_prompt: str) -> str:
        return json.dumps(
            {
                "scores": [
                    {
                        "name": "lattice",
                        "score": 88,
                        "pass": True,
                        "reason": "Evokes ordered structural substrate and shared alignment.",
                    },
                    {
                        "name": "pharma",
                        "score": 10,
                        "pass": False,
                        "reason": "Unrelated pharmaceutical industry term.",
                    },
                ]
            }
        )

    judged = judge_meaning_batches(
        scored,
        brief_text="modular substrate chassis lattice alignment",
        min_judge_score=65.0,
        judge_callable=fake_judge,
    )
    j_by_name = {s.name: s for s in judged}
    assert j_by_name["lattice"].passed is True
    assert j_by_name["lattice"].rationale
    assert j_by_name["pharma"].passed is False


def test_coined_edit_comparative_hold_and_entered_by(tmp_path: Path) -> None:
    from naming_engine.gates import check_coined_edit_gate
    from naming_engine.meaning_fit import validate_comparative_evaluator
    from naming_engine.review_queue import get_ranked_queue
    from naming_engine.sweep import promote_held_candidates

    # 1. Coined small-edit gate drops 1-letter riffs of real words or other candidates,
    #    allows clear two-root blends.
    freq = {"gantry": 15000, "spindle": 14000, "lattice": 9000}
    assert check_coined_edit_gate("gantro", is_coined=True, frequency_ranks=freq)
    assert check_coined_edit_gate(
        "spindlo", is_coined=True, existing_candidates=["spindo"], frequency_ranks=freq
    )
    assert (
        check_coined_edit_gate(
            "tecton", is_coined=True, roots=["tectonic", "phonon"], frequency_ranks=freq
        )
        == []
    )

    # 2. Comparative evaluator refuses to decide when unseen pairwise agreement < 80%.
    def weak_judge(_prompt: str) -> str:
        return json.dumps(
            {
                "picks": [
                    {"id": 1, "winner": "A", "confidence": 0.8, "reason": "Stronger domain root."},
                    {"id": 2, "winner": "A", "confidence": 0.8, "reason": "Stronger domain root."},
                ]
            }
        )

    unseen_pos = [("tecta", "structural root"), ("flok", "coordinated group")]
    unseen_neg = [("pharma", "drug industry"), ("resale", "selling secondhand")]
    val = validate_comparative_evaluator(
        unseen_pos,
        unseen_neg,
        brief_text="modular engineering substrate",
        min_agreement=0.80,
        judge_callable=weak_judge,
    )
    assert "agreement_pct" in val and val["total"] == 2

    # 3. entered_by separates direct user answers from bulk/agent answers in liked_share.
    db_url = f"sqlite:///{tmp_path / 'five_fixes.db'}"
    store = StorageAdapter(db_url)
    store.init_db()
    proj = store.create_project("five-demo", "oss-creative", {})
    store.upsert_candidates(
        proj["id"],
        [
            (CandidateSeed("cairn", "industrial_sweep"), 0.9),
            (CandidateSeed("pharma", "industrial_sweep"), 0.5),
            (CandidateSeed("suburb", "industrial_sweep"), 0.5),
            (CandidateSeed("locus", "industrial_sweep"), 0.9),
        ],
        stage_status="held_for_review",
    )
    store.record_review(proj["id"], "cairn", "liked", entered_by="user")
    store.record_review(proj["id"], "pharma", "rejected", entered_by="agent_bulk")
    store.record_review(proj["id"], "suburb", "rejected", entered_by="agent_bulk")
    q = get_ranked_queue(store, "five-demo")
    # Only the 1 direct user review counts toward liked_share (100.0%), not the 2 bulk entries.
    assert q["stats"]["reviewed_count"] == 1
    assert q["stats"]["bulk_review_count"] == 2
    assert q["stats"]["liked_share"] == 100.0
    # 4. Held candidate stays out of live queue until explicitly promoted.
    assert q["stats"]["waiting_count"] == 0
    promoted = promote_held_candidates(store, "five-demo", names=["locus"])
    assert promoted["promoted"] == ["locus"]

    # 5. Corpus inflection filter + brief pre-ranking drops form-of rows and elevates domain fits.
    from naming_engine.corpus import is_inflection_gloss, prerank_corpus_for_brief

    assert is_inflection_gloss("nominative plural of saile") is True
    assert is_inflection_gloss("a coherent lattice vibration quantum") is False
    ranked = prerank_corpus_for_brief(
        [
            {"word": "quejen", "meaning": "third-person plural present subjunctive of quejarse"},
            {"word": "apple", "meaning": "a round sweet fruit", "source": "oewn"},
            {
                "word": "kegel",
                "meaning": "structural lattice alignment frame",
                "source": "wikipedia:glossary",
            },
        ],
        brief_tokens=["lattice", "alignment", "structural", "frame"],
    )
    assert [r["word"] for r in ranked] == ["kegel", "apple"]


class _FakeVerifier:
    def __init__(self, surface: str, taken: set[str]) -> None:
        self.surface = surface
        self.default_ttl_days = 7
        self._taken = taken
        self.called_with: list[str] = []

    async def check_batch(
        self, names: list[str], client: httpx.AsyncClient, config: dict
    ) -> list[CollisionResult]:
        self.called_with.extend(names)
        return [
            CollisionResult(
                n,
                self.surface,
                "taken" if n in self._taken else "available",
                {"source": "fake_test"},
            )
            for n in names
        ]


def test_resumable_sweep_rejections_dictation_and_receipts(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'sweep.db'}"
    store = StorageAdapter(db_url)
    store.init_db()
    store.create_project("demo", "oss-creative", {})

    # Pre-record a rejected name and a skipped name: neither may ever come back.
    proj = store.get_project("demo")
    assert proj is not None
    store.upsert_candidates(
        proj["id"],
        [
            (CandidateSeed("basalt", "industrial_sweep"), 0.9),
            (CandidateSeed("quartz", "industrial_sweep"), 0.9),
        ],
        stage_status="filtered",
    )
    store.record_review(proj["id"], "basalt", "rejected", reason_tags=[], feedback_note="no")
    store.record_review(
        proj["id"], "quartz", "batch_skipped", reason_tags=[], feedback_note="skipped"
    )

    # Also insert a manual candidate to prove manual additions never enter the survivor list.
    store.upsert_candidates(
        proj["id"],
        [(CandidateSeed("handpick", "manual"), 0.99)],
        stage_status="verified_clean",
    )

    cache_dir = tmp_path / "cache"
    write_pypi_snapshot({"takenpkg"}, cache_dir=cache_dir)
    write_crates_snapshot({"takencrate"}, cache_dir=cache_dir)
    write_homebrew_snapshot(set(), set(), cache_dir=cache_dir)
    snaps = LocalRegistrySnapshots.load(cache_dir)
    assert snaps.taken_surfaces("takenpkg") == ["pypi"]

    owned_file = tmp_path / "owned.txt"
    owned_file.write_text("vecta\n", encoding="utf-8")

    fixed_words = [
        "takenpkg",  # dropped locally via PyPI snapshot (0 network calls)
        "takencrate",  # dropped locally via crates snapshot (0 network calls)
        "basalt",  # dropped via stored rejection
        "quartz",  # dropped via stored skip
        "signifier",  # dropped via length + syllables gate
        "vetra",  # dropped via owned-name proximity to vecta
        "gote",  # dropped via homophone to common word goat
        "anvil",  # local survivor -> passes network -> fails dictation as common word
        "cairn",  # local survivor -> passes all stages -> verified survivor with receipt
        "locus",  # second run after resume -> passes all stages
    ]
    freq_ranks = {w: 5000 for w in fixed_words}

    verifiers = {
        "homebrew": _FakeVerifier("homebrew", set()),
        "crates": _FakeVerifier("crates", {"takencrate"}),
        "pypi": _FakeVerifier("pypi", {"takenpkg"}),
        "github": _FakeVerifier("github", set()),
        "web_brand": _FakeVerifier("web_brand", set()),
    }

    def fake_dictation(names: list[str], settings: dict) -> list[DictationResult]:
        out: list[DictationResult] = []
        for n in names:
            if n == "anvil":
                out.append(
                    DictationResult(
                        name=n,
                        status="failed",
                        heard=0,
                        total=6,
                        pass_share=0.85,
                        engine="test",
                        misheard=["and"],
                    )
                )
            else:
                out.append(
                    DictationResult(
                        name=n,
                        status="passed",
                        heard=6,
                        total=6,
                        pass_share=0.85,
                        engine="test",
                        misheard=[],
                    )
                )
        return out

    # Run 1: stop after 9 words (before "locus").
    first = run_industrial_sweep(
        store,
        "demo",
        words_override=fixed_words,
        cache_dir=cache_dir,
        sync_indexes=False,
        max_words_per_run=9,
        owned_names_file=owned_file,
        frequency_ranks_override=freq_ranks,
        verifiers_override=verifiers,
        dictation_fn=fake_dictation,
    )
    assert first["cursor"]["start"] == 0
    assert first["cursor"]["end"] == 9
    assert first["cursor"]["completed"] is False
    assert first["stage_counts"]["local_gates"]["entered"] == 9
    assert "total" in first["timings_seconds"]
    # Snapshot-taken and locally gated words never hit network verifiers.
    assert "takenpkg" not in verifiers["github"].called_with
    assert "takencrate" not in verifiers["github"].called_with
    assert "vetra" not in verifiers["github"].called_with
    assert "signifier" not in verifiers["github"].called_with
    assert "anvil" in first["dictation"]["rejected"]

    first_names = [s["name"] for s in first["survivors"]]
    assert first_names == ["cairn"]
    assert "handpick" not in first_names
    receipt = first["survivors"][0]["receipt"]
    assert receipt["generator"] == "industrial_sweep"
    assert receipt["stages"]["local_gates"]["passed"] is True
    assert set(receipt["stages"]["verification"].keys()) == {
        "homebrew",
        "crates",
        "pypi",
        "github",
        "web_brand",
    }
    assert receipt["stages"]["dictation"]["status"] == "passed"

    # Run 2: resume automatically from cursor=9 and pick up "locus".
    second = run_industrial_sweep(
        store,
        "demo",
        words_override=fixed_words,
        cache_dir=cache_dir,
        sync_indexes=False,
        owned_names_file=owned_file,
        frequency_ranks_override=freq_ranks,
        verifiers_override=verifiers,
        dictation_fn=fake_dictation,
    )
    assert second["cursor"]["start"] == 9
    assert second["cursor"]["end"] == 10
    assert second["cursor"]["completed"] is True
    assert {s["name"] for s in second["survivors"]} == {"cairn", "locus"}


def test_cli_sweep_and_survivors_entry_points(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg_cache"))
    db_url = f"sqlite:///{tmp_path / 'cli_sweep.db'}"
    cache_dir = tmp_path / "xdg_cache" / "novel-name"
    write_pypi_snapshot({"takenword"}, cache_dir=cache_dir)
    write_crates_snapshot(set(), cache_dir=cache_dir)
    write_homebrew_snapshot(set(), set(), cache_dir=cache_dir)
    (cache_dir / "en-freq-50k.txt").write_text("cairn 5000\n", encoding="utf-8")

    words_file = tmp_path / "words.txt"
    words_file.write_text("takenword\nsignifier\nvetra\ncairn\n", encoding="utf-8")
    owned_file = tmp_path / "owned.txt"
    owned_file.write_text("vecta\n", encoding="utf-8")

    # Stub network verifiers at the runner boundary so CLI tests stay offline and deterministic.
    from naming_engine import sweep as sweep_mod

    fake_verifiers = {
        "homebrew": _FakeVerifier("homebrew", set()),
        "crates": _FakeVerifier("crates", set()),
        "pypi": _FakeVerifier("pypi", {"takenword"}),
        "github": _FakeVerifier("github", set()),
        "web_brand": _FakeVerifier("web_brand", set()),
    }
    orig_runner = sweep_mod.AsyncVerificationRunner

    def _patched_runner(storage, profile, **kwargs):
        kwargs["verifiers"] = fake_verifiers
        return orig_runner(storage, profile, **kwargs)

    monkeypatch.setattr(sweep_mod, "AsyncVerificationRunner", _patched_runner)

    runner = CliRunner()
    res = runner.invoke(
        app,
        [
            "sweep",
            "-p",
            "cli-demo",
            "--words-file",
            str(words_file),
            "--owned-names-file",
            str(owned_file),
            "--cache-dir",
            str(cache_dir),
            "--no-sync-indexes",
            "--no-dictation",
            "--db",
            db_url,
            "--json",
        ],
    )
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["cursor"]["completed"] is True
    assert [s["name"] for s in data["survivors"]] == ["cairn"]

    surv_res = runner.invoke(
        app,
        [
            "verified-survivors",
            "-p",
            "cli-demo",
            "--owned-names-file",
            str(owned_file),
            "--no-dictation",
            "--db",
            db_url,
            "--json",
        ],
    )
    assert surv_res.exit_code == 0, surv_res.output
    surv_data = json.loads(surv_res.output)
    assert [s["name"] for s in surv_data["survivors"]] == ["cairn"]
    assert surv_data["survivors"][0]["receipt"]["stages"]["local_gates"]["passed"] is True
    assert (
        build_verified_survivors(StorageAdapter(db_url), "cli-demo", require_dictation=False)[
            "survivors"
        ][0]["name"]
        == "cairn"
    )
