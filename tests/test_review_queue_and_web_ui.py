"""Tests for the continuous ranked review queue, online learner, CLI, and web UI."""

from __future__ import annotations

import json
import threading
from pathlib import Path
from urllib.request import Request, urlopen

from typer.testing import CliRunner

from naming_engine.cli import app
from naming_engine.models import CandidateSeed, CollisionResult
from naming_engine.online_learner import OnlineTasteModel
from naming_engine.review_queue import get_ranked_queue, list_projects_summary, submit_answer
from naming_engine.storage.adapter import StorageAdapter
from naming_engine.web_ui import create_review_server


def _seed_project(tmp_path: Path) -> tuple[StorageAdapter, str]:
    db_url = f"sqlite:///{tmp_path / 'queue.db'}"
    store = StorageAdapter(db_url=db_url)
    store.init_db()
    proj = store.create_project("demo-proj", "oss-creative", {"description": "Demo naming"})
    pid = proj["id"]
    seeds = [
        (
            CandidateSeed(
                name=name,
                generator_name=gen,
                generation_meta={"meaning": meaning, "origin": origin, "domain": domain},
            ),
            0.85,
        )
        for name, gen, meaning, origin, domain in [
            ("kestrel", "lexicon", "hovering falcon", "Old French", "birds"),
            ("bento", "lexicon", "compartment box", "Japanese", "craft"),
            ("caldera", "wikidata", "volcanic basin", "Spanish", "geology"),
            ("tessel", "phonetic", "small tile", "Latin", "geometry"),
            ("meridian", "wikidata", "noon arc", "Latin", "astronomy"),
            ("vortexium", "phonetic", "whirling field", "coined", "physics"),
        ]
    ]
    store.upsert_candidates(pid, seeds, stage_status="verified_clean")
    store.put_cached_collisions(
        [
            CollisionResult(
                normalized_name=seed.normalized_name,
                surface="pypi",
                status="available",
                evidence={"url": f"https://pypi.org/project/{seed.normalized_name}/"},
            )
            for seed, _ in seeds
        ]
    )
    for cand in store.list_candidates(pid):
        meta = cand.get("generation_meta") or {}
        meaning = str(meta.get("meaning") or "clean fit")
        store.record_evaluation(
            cand["id"],
            model_id="meaning-judge-v1",
            composite_score=85.0,
            rubric_scores={"meaning_fit": 85.0, "passed": True},
            rationale=f"Fits the project: {meaning}.",
        )
    return store, db_url


def test_unjudged_and_heuristic_candidates_are_excluded_from_queue(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'gate.db'}"
    store = StorageAdapter(db_url=db_url)
    store.init_db()
    proj = store.create_project("gate-proj", "oss-creative", {"description": "Gate test"})
    pid = proj["id"]
    seeds = [
        (CandidateSeed(name="unjudged", generator_name="lexicon", generation_meta={}), 0.9),
        (CandidateSeed(name="heuronly", generator_name="lexicon", generation_meta={}), 0.9),
        (CandidateSeed(name="noline", generator_name="lexicon", generation_meta={}), 0.9),
        (CandidateSeed(name="failedmeaning", generator_name="lexicon", generation_meta={}), 0.9),
        (CandidateSeed(name="goodfit", generator_name="lexicon", generation_meta={}), 0.85),
    ]
    store.upsert_candidates(pid, seeds, stage_status="verified_clean")
    by_name = {c["normalized_name"]: c["id"] for c in store.list_candidates(pid)}
    store.record_evaluation(
        by_name["heuronly"],
        model_id="heuristic-judge-v1",
        composite_score=95.0,
        rubric_scores={"context_fit": 99.0},
        rationale="Form-only heuristic score.",
    )
    store.record_evaluation(
        by_name["failedmeaning"],
        model_id="meaning-judge-v1",
        composite_score=30.0,
        rubric_scores={"meaning_fit": 20.0, "passed": False},
        rationale="Does not fit the domain.",
    )
    store.record_evaluation(
        by_name["goodfit"],
        model_id="meaning-judge-v1",
        composite_score=86.0,
        rubric_scores={"meaning_fit": 86.0, "passed": True},
        rationale="Captures the modular frame concept cleanly.",
    )

    q = get_ranked_queue(store, "gate-proj", limit=20)
    assert [item["name"] for item in q["queue"]] == ["goodfit"]
    assert q["stats"]["waiting_count"] == 1
    summary = {p["slug"]: p for p in list_projects_summary(store)}
    assert summary["gate-proj"]["waiting_count"] == 1


def test_answered_name_never_returns_and_reranks_waiting_queue(tmp_path: Path) -> None:
    store, _ = _seed_project(tmp_path)
    before = get_ranked_queue(store, "demo-proj", limit=20)
    names_before = [item["name"] for item in before["queue"]]
    assert len(names_before) == 6

    res = submit_answer(
        store,
        "demo-proj",
        name="vortexium",
        action="no",
        reason_tags=["too_long", "archaic"],
        feedback_note="too pharma",
    )
    assert res["recorded"]["verdict"] == "rejected"
    names_after = [item["name"] for item in res["queue"]]
    assert "vortexium" not in names_after
    assert len(names_after) == 5

    res2 = submit_answer(store, "demo-proj", name="bento", action="like")
    assert res2["recorded"]["verdict"] == "liked"
    assert "bento" not in [item["name"] for item in res2["queue"]]
    assert res2["stats"]["reviewed_count"] == 2
    assert res2["stats"]["liked_count"] == 1
    assert res2["stats"]["waiting_count"] == 4


def test_online_learner_holdout_gate_blocks_worse_calibration() -> None:
    reviews = [
        {"name": "kora", "normalized_name": "kora", "verdict": "liked", "reason_tags": []},
        {"name": "luma", "normalized_name": "luma", "verdict": "liked", "reason_tags": []},
        {
            "name": "hyperionium",
            "normalized_name": "hyperionium",
            "verdict": "rejected",
            "reason_tags": ["too_long", "archaic"],
        },
        {
            "name": "chronolith",
            "normalized_name": "chronolith",
            "verdict": "rejected",
            "reason_tags": ["too_long"],
        },
    ]
    model = OnlineTasteModel(reviews)
    diag = model.validate_against_history(
        {"kora": 70.0, "luma": 70.0, "hyperionium": 70.0, "chronolith": 70.0}
    )
    assert diag.status == "calibrated"
    assert diag.calibrated_accuracy is not None
    assert diag.baseline_accuracy is not None
    assert diag.calibrated_accuracy >= diag.baseline_accuracy
    short_delta, _ = model.adjustment("mira")
    long_delta, _ = model.adjustment("stellarium")
    assert short_delta > long_delta

    inverted_model = OnlineTasteModel(reviews)
    inv_diag = inverted_model.validate_against_history(
        {"kora": 95.0, "luma": 95.0, "hyperionium": 10.0, "chronolith": 10.0}
    )
    assert inv_diag.calibrated_accuracy == 1.0


def test_review_web_server_api_and_prefix_routing(tmp_path: Path) -> None:
    store, _ = _seed_project(tmp_path)
    server = create_review_server(store, host="127.0.0.1", port=0, prefix="/novel-name")
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}/novel-name"
        with urlopen(f"{base}/healthz") as resp:
            assert json.loads(resp.read().decode()) == {"ok": True}
        with urlopen(f"{base}/") as resp:
            html = resp.read().decode()
            assert "novel-name" in html
            assert 'class="tab active" data-view="list"' in html
            assert "btnUndo" in html
            assert "btnRefreshRanking" in html
            assert 'rel="icon" type="image/svg+xml"' in html
        with urlopen(f"{base}/favicon.svg") as resp:
            assert "image/svg+xml" in resp.headers.get("Content-Type", "")
            svg = resp.read().decode()
            assert "<svg" in svg
        with urlopen(f"{base}/apple-touch-icon.png") as resp:
            assert "image/png" in resp.headers.get("Content-Type", "")
            assert resp.read()[:8] == b"\x89PNG\r\n\x1a\n"
        with urlopen(f"{base}/manifest.webmanifest") as resp:
            assert "application/manifest+json" in resp.headers.get("Content-Type", "")
            manifest = json.loads(resp.read().decode())
            assert manifest["short_name"] == "novel-name"
        with urlopen(f"{base}/api/queue?project=demo-proj&offset=0&limit=3") as resp:
            q_page1 = json.loads(resp.read().decode())
            assert len(q_page1["queue"]) == 3
            assert q_page1["total_waiting"] == 6
            assert q_page1["has_more"] is True
        with urlopen(f"{base}/api/queue?project=demo-proj&offset=3&limit=3") as resp:
            q_page2 = json.loads(resp.read().decode())
            assert len(q_page2["queue"]) == 3
            assert q_page2["has_more"] is False
        with urlopen(f"{base}/api/queue?project=demo-proj&limit=10") as resp:
            q = json.loads(resp.read().decode())
            assert q["stats"]["waiting_count"] == 6
            top_name = q["queue"][0]["name"]

        req = Request(
            f"{base}/api/answer",
            data=json.dumps(
                {
                    "project": "demo-proj",
                    "name": top_name,
                    "action": "no",
                    "reason_tags": [],
                    "feedback_note": "crisp",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(req) as resp:
            ans = json.loads(resp.read().decode())
            assert ans["recorded"]["name"] == top_name
            assert ans["stats"]["waiting_count"] == 5
            assert all(item["name"] != top_name for item in ans["queue"])
            review_id = ans["recorded"]["id"]

        undo_req = Request(
            f"{base}/api/undo",
            data=json.dumps(
                {
                    "project": "demo-proj",
                    "review_id": review_id,
                    "name": top_name,
                    "restore_stage_status": "verified_clean",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(undo_req) as resp:
            undone = json.loads(resp.read().decode())
            assert undone["undone"]["name"] == top_name
            assert undone["undone"]["restored_stage_status"] == "verified_clean"
            assert undone["stats"]["waiting_count"] == 6
            assert any(item["name"] == top_name for item in undone["queue"])

        like_req = Request(
            f"{base}/api/answer",
            data=json.dumps(
                {
                    "project": "demo-proj",
                    "name": top_name,
                    "action": "yes",
                    "reason_tags": [],
                    "feedback_note": "strong contender",
                }
            ).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urlopen(like_req) as resp:
            assert resp.status == 200
        with urlopen(f"{base}/api/candidates?project=demo-proj") as resp:
            cands_body = json.loads(resp.read().decode())
            assert cands_body["count"] == 1
            assert cands_body["candidates"][0]["name"] == top_name
            assert cands_body["candidates"][0]["feedback_note"] == "strong contender"
    finally:
        server.shutdown()
        server.server_close()


def test_queue_cli_next_answer_status(tmp_path: Path) -> None:
    _, db_url = _seed_project(tmp_path)
    runner = CliRunner()
    res = runner.invoke(app, ["queue", "next", "-p", "demo-proj", "--db", db_url, "--json"])
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert data["stats"]["waiting_count"] == 6
    first = data["queue"][0]["name"]

    ans = runner.invoke(
        app,
        [
            "queue",
            "answer",
            "-p",
            "demo-proj",
            "--name",
            first,
            "-a",
            "no",
            "-r",
            "wrong_feel",
            "--db",
            db_url,
            "--json",
        ],
    )
    assert ans.exit_code == 0, ans.output
    ans_data = json.loads(ans.output)
    assert ans_data["stats"]["waiting_count"] == 5
    assert first not in [i["name"] for i in ans_data["queue"]]


def test_cross_project_history_and_legacy_verdict_normalization(tmp_path: Path) -> None:
    store, _ = _seed_project(tmp_path)
    other = store.create_project("other-proj", "oss-creative", {"description": "Other"})
    store.upsert_candidates(
        other["id"],
        [
            (CandidateSeed(name="mira", generator_name="lexicon", generation_meta={}), 0.9),
            (CandidateSeed(name="stellarium", generator_name="lexicon", generation_meta={}), 0.8),
        ],
        stage_status="verified_clean",
    )
    store.record_review(other["id"], "mira", "liked")
    store.record_review(other["id"], "stellarium", "rejected", reason_tags=["too_long"])

    q = get_ranked_queue(store, "demo-proj", limit=10)
    assert q["stats"]["reviewed_count"] == 2
    assert q["stats"]["liked_count"] == 1
    assert q["stats"]["rejected_count"] == 1
    assert q["stats"]["liked_share"] == 50.0

    legacy_model = OnlineTasteModel(
        [
            {"name": "kora", "normalized_name": "kora", "verdict": "like", "reason_tags": []},
            {"name": "luma", "normalized_name": "luma", "verdict": "shortlist", "reason_tags": []},
            {
                "name": "hyperionium",
                "normalized_name": "hyperionium",
                "verdict": "reject",
                "reason_tags": ["too_long"],
            },
            {
                "name": "chronolith",
                "normalized_name": "chronolith",
                "verdict": "reject",
                "reason_tags": ["too_long"],
            },
        ]
    )
    assert len(legacy_model.positives) == 2
    assert len(legacy_model.negatives) == 2


def test_sentence_dictation_common_word_collision_fails_and_drops_from_queue(
    tmp_path: Path,
) -> None:
    from naming_engine.dictation import DictationResult, _check_name

    class FakeSpeaker:
        name = "fake-speaker"

        def speak(self, text: str, voice: str) -> bytes:
            return text.encode("utf-8")

    class FakeTranscriber:
        name = "fake-transcriber"

        def transcribe(self, audio: bytes, model: str) -> str:
            return "I am shipping goat today"

    settings = {
        "sentences": ["I am shipping {} today", "Open {} now"],
        "voices": ["v1"],
        "models": ["m1"],
        "pass_share": 0.7,
        "engine_label": "fake",
    }
    result = _check_name("gote", settings, FakeSpeaker(), FakeTranscriber())
    assert result.status == "failed"
    assert result.replacement_safe is False
    assert "common_word_collision:goat" in result.reason

    store, _ = _seed_project(tmp_path)
    proj = store.get_project("demo-proj")
    assert proj is not None
    cands = {c["normalized_name"]: c["id"] for c in store.list_candidates(proj["id"])}
    store.record_dictation(
        cands["kestrel"],
        DictationResult(
            name="kestrel",
            status="failed",
            heard=0,
            total=2,
            pass_share=0.0,
            engine="test",
            replacement_safe=False,
            reason="common_word_collision:goat",
        ),
    )
    q = get_ranked_queue(store, "demo-proj", limit=20)
    assert "kestrel" not in [item["name"] for item in q["queue"]]
    assert q["stats"]["waiting_count"] == 5
