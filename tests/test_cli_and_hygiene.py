"""CLI end-to-end tests (AC6, AC7, AC9)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from naming_engine.cli import app

runner = CliRunner()


def test_cli_help_identifies_novel_name() -> None:
    result = runner.invoke(app, ["--help"], env={"NO_COLOR": "1", "TERM": "dumb"})

    assert result.exit_code == 0, result.output
    assert "Usage: nn " in result.output
    assert "novel-name (CLI: nn)" in result.output


def test_cli_init_uses_xdg_data_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.delenv("NAMING_DB_URL", raising=False)

    result = runner.invoke(app, ["init", "--project", "demo"])

    assert result.exit_code == 0, result.output
    assert (tmp_path / "novel-name" / "naming.db").is_file()


def test_cli_init_generate_review_export_flow(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'cli.db'}"
    res = runner.invoke(
        app,
        [
            "init",
            "--project",
            "sample-cli",
            "--profile",
            "oss-package",
            "--seeds",
            "relay,post,mail",
            "--db",
            db_url,
        ],
    )
    assert res.exit_code == 0, res.output

    res = runner.invoke(
        app,
        [
            "generate",
            "--project",
            "sample-cli",
            "--limit",
            "40",
            "--generators",
            "phonetic_synth",
            "--db",
            db_url,
        ],
    )
    assert res.exit_code == 0, res.output
    gen_data = json.loads(res.output)
    assert gen_data["raw"] > 0

    res = runner.invoke(
        app,
        [
            "review",
            "--project",
            "sample-cli",
            "--name",
            "crisp",
            "--verdict",
            "liked",
            "--tag",
            "punchy",
            "--note",
            "great mouthfeel",
            "--db",
            db_url,
        ],
    )
    assert res.exit_code == 0, res.output

    out_file = tmp_path / "export.json"
    res = runner.invoke(
        app,
        ["export", "--project", "sample-cli", "--output", str(out_file), "--db", db_url],
    )
    assert res.exit_code == 0, res.output
    exported = json.loads(out_file.read_text(encoding="utf-8"))
    assert exported["project"]["slug"] == "sample-cli"
    liked = exported["taste_context"]["liked_and_locked"]
    assert any(item["name"] == "crisp" and item["verdict"] == "liked" for item in liked)


def test_public_repo_contains_no_private_references() -> None:
    repo_root = Path(__file__).resolve().parents[1]
    forbidden = ("sergeiwallace.com", "bms-corp", "acn-windows", "ai-harness/config")
    for path in (repo_root / "src").rglob("*"):
        if path.is_file():
            content = path.read_text(encoding="utf-8", errors="ignore")
            for term in forbidden:
                assert term not in content, f"Forbidden private ref {term} in {path}"
