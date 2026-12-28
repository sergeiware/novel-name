"""The dictation stage at the CLI and MCP surfaces, with a fake speaker and transcriber."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from naming_engine import dictation
from naming_engine.cli import app
from naming_engine.mcp_server import handle_rpc_message
from naming_engine.models import CandidateSeed
from naming_engine.storage.adapter import StorageAdapter

runner = CliRunner()


class FakeSpeaker:
    name = "piper"

    def speak(self, text: str, voice: str) -> dictation.Audio:
        return dictation.Audio(samples=text, rate=16000)


class FakeTranscriber:
    """Writes back what was said, apart from the words it is told to mishear."""

    name = "faster_whisper"
    mishears = {
        "enno": "then no",
        "steelworker": "Steel Worker",
        "novel name repo": "Novel-NameRepo",
    }

    def transcribe(self, audio: dictation.Audio, model: str) -> str:
        text = audio.samples
        for said, heard in self.mishears.items():
            text = text.replace(said, heard)
        # One model loses the first "run", though a carrier sentence says it again later.
        return text.replace("run", "ran", 1) if model == "small.en" else text


@pytest.fixture
def engines(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(dictation._CUSTOM_SPEAKERS, "piper", FakeSpeaker())
    monkeypatch.setitem(dictation._CUSTOM_TRANSCRIBERS, "faster_whisper", FakeTranscriber())


@pytest.fixture
def db(tmp_path: Path) -> str:
    """A project with four collision-free names, waiting for dictation."""
    url = f"sqlite:///{tmp_path / 'names.db'}"
    store = StorageAdapter(db_url=url)
    store.init_db()
    project = store.create_project("demo", "oss-package", {"seeds": ["rig"]})
    names = ["enno", "steelworker", "novel-name", "run"]
    store.upsert_candidates(
        project["id"],
        [(CandidateSeed(n, "test"), 0.5) for n in names],
        stage_status="verified_clean",
    )
    return url


def survivors(db: str) -> dict[str, dict[str, Any]]:
    result = runner.invoke(app, ["survivors", "-p", "demo", "--format", "json", "--db", db])
    assert result.exit_code == 0, result.output
    return {row["name"]: row for row in json.loads(result.output)}


def test_names_when_dictated_then_only_those_written_back_are_ready(db: str, engines: None) -> None:
    result = runner.invoke(app, ["dictation", "-p", "demo", "--db", db])

    assert result.exit_code == 0, result.output
    checked = {r["name"]: r for r in json.loads(result.output)["results"]}
    assert {n: r["status"] for n, r in checked.items()} == {
        "enno": "failed",
        "steelworker": "passed",
        "novel-name": "passed",
        "run": "failed",
    }
    assert (checked["enno"]["heard"], checked["enno"]["total"]) == (0, 12)
    assert checked["steelworker"]["share"] == 1.0
    assert "then no" in checked["enno"]["misheard"][0]["heard"]
    assert "Open the ran repo and run the tests." in {
        m["heard"] for m in checked["run"]["misheard"]
    }
    rows = survivors(db)
    assert {n for n, r in rows.items() if r["ready_for_review"]} == {"steelworker", "novel-name"}
    assert "then no" in rows["enno"]["dictation"]["misheard"][0]["heard"]


def test_review_doc_when_exported_then_holds_back_names_without_a_pass(
    db: str, engines: None
) -> None:
    export = ["export", "-p", "demo", "--format", "review-md", "--db", db]
    before = runner.invoke(app, export).output
    assert "`steelworker`" not in before and "4 more survivors" in before

    runner.invoke(app, ["dictation", "-p", "demo", "--db", db])

    after = runner.invoke(app, export).output
    assert "`steelworker`" in after and "passed 12/12" in after
    assert "`enno`" not in after and "2 more survivors" in after


def test_exported_review_doc_when_filled_in_then_the_verdict_imports(
    db: str, engines: None, tmp_path: Path
) -> None:
    runner.invoke(app, ["dictation", "-p", "demo", "--name", "steelworker", "--db", db])
    doc = tmp_path / "review.md"
    runner.invoke(app, ["export", "-p", "demo", "--format", "review-md", "-o", doc, "--db", db])
    doc.write_text(doc.read_text().replace("passed 12/12 |  |  |", "passed 12/12 | liked | yes |"))

    result = runner.invoke(app, ["import-review", "-p", "demo", "-f", str(doc), "--db", db])

    assert json.loads(result.output)["reviews_imported"] == 1, result.output


def test_strict_export_requires_reasoning_then_uses_the_latest_evaluation(
    db: str, engines: None, tmp_path: Path
) -> None:
    args = ["-p", "demo", "--db", db]
    name_args = [*args, "--name", "steelworker"]
    assert runner.invoke(app, ["dictation", *name_args]).exit_code == 0
    doc = tmp_path / "review.md"
    export = ["export", *args, "--format", "review-md"]
    strict = [*export, "--require-reasoning", "-o", str(doc)]

    missing = runner.invoke(app, strict)
    assert missing.exit_code == 1, missing.output
    assert "missing-reasoning: steelworker" in missing.stderr
    assert not doc.exists()
    permissive = runner.invoke(app, export)
    assert permissive.exit_code == 0, permissive.output
    assert "| Reasoning |" in permissive.output and "| Missing reasoning |" in permissive.output

    evaluation = ["--model", "reviewer", "--score", "0.8", "--rationale"]
    evaluate = ["evaluate", *name_args, *evaluation]
    blank = runner.invoke(app, [*evaluate, " \n "])
    assert blank.exit_code == 1 and "Rationale must not be blank" in blank.stderr
    unknown = runner.invoke(app, ["evaluate", *args, "--name", "absent", *evaluation, "A reason"])
    assert unknown.exit_code == 1 and "Unknown candidate: absent" in unknown.stderr
    for rationale in ("Earlier idea", "Evokes a rig | crew.\nFits the brief."):
        saved = runner.invoke(app, [*evaluate, rationale])
        assert saved.exit_code == 0, saved.output

    result = runner.invoke(app, strict)
    assert result.exit_code == 0, result.output
    markdown = doc.read_text()
    assert "| Evokes a rig / crew. Fits the brief. |" in markdown
    assert "Earlier idea" not in markdown


def test_missing_extra_when_dictated_then_not_tested_and_never_ready(
    db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setitem(sys.modules, "piper_tts", None)

    result = runner.invoke(app, ["dictation", "-p", "demo", "--name", "steelworker", "--db", db])

    assert result.exit_code == 1
    payload = json.loads(result.output)
    assert payload["outcomes"] == {"not_tested": 1}
    assert "novel-name[dictation]" in payload["results"][0]["reason"]
    row = survivors(db)["steelworker"]
    assert row["dictation"]["status"] == "not_tested"
    assert row["ready_for_review"] is False


def test_one_voice_when_configured_then_the_check_is_refused(db: str, engines: None) -> None:
    store = StorageAdapter(db_url=db)
    overrides = {"dictation": {"voices": ["only-one"]}}
    store.create_project("demo", "oss-package", {"profile_overrides": overrides})

    result = runner.invoke(app, ["dictation", "-p", "demo", "--db", db])

    assert result.exit_code == 1
    assert "at least two" in result.output


def test_mcp_tools_when_called_then_generate_dictate_and_list_survivors(
    db: str, engines: None
) -> None:
    store = StorageAdapter(db_url=db)

    def call(tool: str, **arguments: Any) -> dict[str, Any]:
        params = {"name": tool, "arguments": {"project": "demo", **arguments}}
        reply = handle_rpc_message(store, {"id": 1, "method": "tools/call", "params": params})
        assert reply
        text = reply["result"]["content"][0]["text"]
        assert reply["result"]["isError"] is False, text
        return json.loads(text)

    assert call("naming_generate", limit=50)["inserted"] > 0
    assert call("naming_dictation", names=["steelworker"])["outcomes"] == {"passed": 1}
    ready = [s for s in call("naming_get_survivors")["survivors"] if s["ready_for_review"]]
    assert [s["name"] for s in ready] == ["steelworker"]
