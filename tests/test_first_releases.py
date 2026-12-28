"""Run each first-release package through its command line."""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest

USAGE_ERROR = 2


@pytest.fixture
def command(monkeypatch):
    root = Path(__file__).parents[1] / "first-releases"

    def load(name):
        for key in [k for k in sys.modules if k == name or k.startswith(f"{name}.")]:
            monkeypatch.delitem(sys.modules, key)
        monkeypatch.syspath_prepend(str(root / name / "src"))
        module = importlib.import_module(f"{name}.cli")
        assert root in Path(module.__file__).parents
        return module.main

    return load


def test_binto_accepts_a_registry_and_names_a_duplicate(command, tmp_path, capsys):
    main = command("binto")
    row = "- {id: a, title: A, path: /a, upstream: 'http://127.0.0.1:9', kind: external}\n"
    apps = tmp_path / "apps.yaml"
    apps.write_text(row)
    assert main(["check", str(apps)]) == 0
    apps.write_text(row * 2)
    assert main(["check", str(apps)]) == USAGE_ERROR
    assert "duplicate id 'a'" in capsys.readouterr().err


def test_gravion_rejects_a_broken_manifest_and_prints_its_schema(
    command, tmp_path, capsys
):
    main = command("gravion")
    bad = tmp_path / "gravion.module.toml"
    bad.write_text('name = "x"\n')
    assert main(["manifest", "validate", str(bad)]) == USAGE_ERROR
    assert "INVALID" in capsys.readouterr().out
    assert main(["manifest", "schema"]) == 0
    assert json.loads(capsys.readouterr().out)["title"] == "Gravion Module Manifest"


def test_magist_groups_by_status_and_hides_closed(command, tmp_path, capsys):
    main = command("magist")
    rows = [
        {"id": "T-2", "title": "later", "status": "open", "priority": 2},
        {
            "id": "T-1",
            "title": "first",
            "status": "open",
            "priority": 0,
            "assignee": "ann",
        },
        {"id": "T-3", "title": "old", "status": "closed", "priority": 1},
    ]
    export = tmp_path / "issues.jsonl"
    export.write_text("\n".join(json.dumps(row) for row in rows))
    assert main([str(export)]) == 0
    assert capsys.readouterr().out == "open (2)\n  P0 T-1  first  @ann\n  P2 T-2  later\n"
    assert main([str(tmp_path / "none")]) == USAGE_ERROR


def test_mezzi_stops_at_a_failure_and_resumes_there(command, tmp_path, capfd):
    main = command("mezzi")
    marker = tmp_path / "ready"
    probe = f"import pathlib,sys; sys.exit(not pathlib.Path({str(marker)!r}).exists())"
    python = json.dumps(sys.executable)
    flow = tmp_path / "flow.toml"
    flow.write_text(
        f'[step.build]\nrun = [{python}, "-c", {json.dumps(probe)}]\nneeds = ["test"]\n'
        f'[step.test]\nrun = [{python}, "-c", "pass"]\n'
    )
    assert main(["plan", str(flow)]) == 0
    assert capfd.readouterr().out == "test\nbuild\n"
    assert main(["run", str(flow)]) == 1
    marker.touch()
    capfd.readouterr()
    assert main(["run", str(flow)]) == 0
    assert capfd.readouterr().out == "skip test\nrun  build\n"
