from __future__ import annotations

import json
from pathlib import Path

import yaml
from typer.testing import CliRunner

from naming_engine.cli import app
from naming_engine.profiles import RIFF_OPERATIONS_FILE

ROOT = Path(__file__).resolve().parent.parent
runner = CliRunner()


def test_export_carries_the_ranking_lens_with_the_licence_notice(tmp_path: Path) -> None:
    db = f"sqlite:///{tmp_path / 'n.db'}"
    runner.invoke(
        app, ["init", "-p", "demo", "--profile", "oss-package", "--seeds", "relay", "--db", db]
    )

    result = runner.invoke(app, ["export", "-p", "demo", "--db", db])

    assert result.exit_code == 0, result.output
    lens = json.loads(result.output)["ranking_lens"]
    assert "Muratcan Koylan" in lens["source"] and "MIT" in lens["source"]
    assert any("swapping the nouns" in c for c in lens["checks"])
    assert any("invent" in c for c in lens["checks"])
    assert {o["word"] for o in lens["operations"]} >= {"Neologistic", "Exaptation"}


def test_the_operations_command_lists_each_operation_with_its_ask() -> None:
    result = runner.invoke(app, ["operations"])

    assert result.exit_code == 0, result.output
    assert "Exaptation: Find a by-product or discarded feature." in result.output


def test_the_data_file_names_its_source_commit_and_keeps_the_licence_text() -> None:
    data = yaml.safe_load(RIFF_OPERATIONS_FILE.read_text(encoding="utf-8"))

    assert data["source"]["commit"] == "b17e95e486dedd2272619d472210c0876f80648b"
    notices = (ROOT / "THIRD_PARTY_NOTICES.md").read_text(encoding="utf-8")
    assert "Copyright (c) 2026 Muratcan Koylan" in notices
    assert "Permission is hereby granted" in notices
