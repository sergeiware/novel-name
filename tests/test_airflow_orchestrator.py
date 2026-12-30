from __future__ import annotations

import ast
import json
from pathlib import Path

import httpx
import pytest
import respx
from typer.testing import CliRunner

from naming_engine.cli import app
from naming_engine.orchestrator import (
    OrchestratorConfig,
    build_airflow_dag,
    build_nn_run_argv,
    build_nn_run_conf,
    load_orchestrator_config,
    render_airflow_dag_file,
    trigger_airflow_run,
)


def test_load_orchestrator_config_defaults_and_toml_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVEL_NAME_ORCHESTRATOR", raising=False)
    monkeypatch.delenv("NOVEL_NAME_AIRFLOW_URL", raising=False)
    monkeypatch.delenv("NOVEL_NAME_AIRFLOW_DAG_ID", raising=False)

    missing = tmp_path / "missing.toml"
    default_cfg = load_orchestrator_config(missing)
    assert default_cfg.mode == "local"
    assert default_cfg.dag_id == "novel_name_run"

    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[orchestrator]\nmode = "airflow"\n\n'
        '[airflow]\nbase_url = "http://airflow.local:8080/"\n'
        'dag_id = "custom_naming_dag"\nretries = 4\nretry_delay_seconds = 120\n',
        encoding="utf-8",
    )
    loaded = load_orchestrator_config(cfg_file)
    assert loaded.mode == "airflow"
    assert loaded.airflow_base_url == "http://airflow.local:8080"
    assert loaded.dag_id == "custom_naming_dag"
    assert loaded.retries == 4
    assert loaded.retry_delay_seconds == 120

    with pytest.raises(ValueError, match="local.*airflow"):
        load_orchestrator_config(cfg_file, mode_override="kubernetes")


def test_build_nn_run_argv_forces_local_orchestrator_and_preserves_flags(tmp_path: Path) -> None:
    frame = tmp_path / "frame.yaml"
    frame.write_text("project: demo\n", encoding="utf-8")
    conf = build_nn_run_conf(
        "demo",
        generate_limit=200,
        verify_limit=50,
        dictation_limit=10,
        judge_limit=15,
        top=12,
        generators=["lexicon_miner", "creative_riffer"],
        surfaces=["pypi", "crates"],
        frame_file=frame,
        no_dictation=True,
        backend="heuristic",
    )
    argv = build_nn_run_argv(conf, python_executable="/usr/bin/python3")
    assert argv[:4] == ["/usr/bin/python3", "-m", "naming_engine.cli", "run"]
    assert "--orchestrator" in argv
    assert argv[argv.index("--orchestrator") + 1] == "local"
    assert "--no-dictation" in argv
    assert "--json" in argv
    assert "lexicon_miner,creative_riffer" in argv
    assert "pypi,crates" in argv


@respx.mock
def test_trigger_airflow_run_posts_expected_conf_and_cli_dispatches(tmp_path: Path) -> None:
    route = respx.post("http://airflow.test:8080/api/v1/dags/novel_name_run/dagRuns").mock(
        return_value=httpx.Response(
            200,
            json={
                "dag_id": "novel_name_run",
                "dag_run_id": "nn-demo-20261230T170000Z",
                "state": "queued",
                "conf": {"project": "demo"},
            },
        )
    )
    cfg = OrchestratorConfig(
        mode="airflow",
        airflow_base_url="http://airflow.test:8080",
        dag_id="novel_name_run",
    )
    receipt = trigger_airflow_run(cfg, build_nn_run_conf("demo", generate_limit=100))
    assert route.called
    assert receipt["orchestrator"] == "airflow"
    assert receipt["dag_run_id"] == "nn-demo-20261230T170000Z"
    assert receipt["state"] == "queued"

    cfg_file = tmp_path / "config.toml"
    cfg_file.write_text(
        '[orchestrator]\nmode = "airflow"\n[airflow]\nbase_url = "http://airflow.test:8080"\n',
        encoding="utf-8",
    )
    res = CliRunner().invoke(
        app,
        ["run", "-p", "demo", "--config", str(cfg_file), "--json"],
    )
    assert res.exit_code == 0, res.output
    payload = json.loads(res.stdout)
    assert payload["orchestrator"] == "airflow"
    assert payload["dag_id"] == "novel_name_run"


def test_render_airflow_dag_file_and_cli_command(tmp_path: Path) -> None:
    source = render_airflow_dag_file(dag_id="nn_prod", retries=3, retry_delay_seconds=90)
    ast.parse(source)
    assert "build_airflow_dag" in source
    assert "'nn_prod'" in source

    out_path = tmp_path / "dags" / "novel_name_dag.py"
    res = CliRunner().invoke(
        app,
        ["airflow-dag", "--dag-id", "nn_prod", "--retries", "3", "--out", str(out_path)],
    )
    assert res.exit_code == 0, res.output
    assert out_path.is_file()
    ast.parse(out_path.read_text(encoding="utf-8"))


def test_build_airflow_dag_errors_clearly_when_extra_not_installed() -> None:
    with pytest.raises(RuntimeError, match=r"novel-name\[airflow\]"):
        build_airflow_dag()
