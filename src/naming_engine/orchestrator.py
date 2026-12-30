"""Optional config-driven Airflow orchestrator adapter (OS-agnostic).

Keeps `nn run` as the single source of truth:
- `orchestrator = "local"` (default) runs `naming_engine.pipeline.run_pipeline` in-process.
- `orchestrator = "airflow"` triggers an Airflow DAG run via the Airflow REST API (`httpx`),
  and the Airflow DAG task delegates straight back to `nn run --orchestrator local` with
  Airflow retries, UI visibility, and structured telemetry.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tomllib
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import httpx

OrchestratorMode = Literal["local", "airflow"]
DEFAULT_CONFIG_PATH = Path.home() / ".config" / "novel-name" / "config.toml"
DEFAULT_DAG_ID = "novel_name_run"


@dataclass(frozen=True)
class OrchestratorConfig:
    mode: OrchestratorMode = "local"
    airflow_base_url: str = "http://127.0.0.1:8080"
    dag_id: str = DEFAULT_DAG_ID
    retries: int = 2
    retry_delay_seconds: int = 60
    timeout_seconds: float = 30.0
    airflow_username: str | None = None
    airflow_password: str | None = None
    airflow_token: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("airflow_password", None)
        data.pop("airflow_token", None)
        return data


def _validate_mode(raw: str) -> OrchestratorMode:
    cleaned = raw.strip().lower()
    if cleaned not in ("local", "airflow"):
        raise ValueError(f"orchestrator must be 'local' or 'airflow', got {raw!r}")
    return cleaned  # type: ignore[return-value]


def load_orchestrator_config(
    config_path: Path | None = None,
    *,
    mode_override: str | None = None,
) -> OrchestratorConfig:
    """Load orchestrator settings at call time from TOML config and environment."""
    resolved_path = config_path
    if resolved_path is None:
        env_cfg = os.environ.get("NOVEL_NAME_CONFIG", "").strip()
        resolved_path = Path(env_cfg).expanduser() if env_cfg else DEFAULT_CONFIG_PATH

    raw_data: dict[str, Any] = {}
    if resolved_path.is_file():
        loaded = tomllib.loads(resolved_path.read_text(encoding="utf-8"))
        section = loaded.get("orchestrator", {})
        if isinstance(section, str):
            raw_data["mode"] = section
        elif isinstance(section, dict):
            raw_data.update(section)
        airflow_sec = loaded.get("airflow", {})
        if isinstance(airflow_sec, dict):
            for key, target in (
                ("base_url", "airflow_base_url"),
                ("dag_id", "dag_id"),
                ("retries", "retries"),
                ("retry_delay_seconds", "retry_delay_seconds"),
                ("timeout_seconds", "timeout_seconds"),
            ):
                if key in airflow_sec and target not in raw_data:
                    raw_data[target] = airflow_sec[key]

    env_mode = os.environ.get("NOVEL_NAME_ORCHESTRATOR", "").strip()
    mode = _validate_mode(mode_override or env_mode or str(raw_data.get("mode", "local")))
    base_url = (
        os.environ.get("NOVEL_NAME_AIRFLOW_URL", "").strip()
        or str(raw_data.get("airflow_base_url", "http://127.0.0.1:8080"))
    ).rstrip("/")
    dag_id = os.environ.get("NOVEL_NAME_AIRFLOW_DAG_ID", "").strip() or str(
        raw_data.get("dag_id", DEFAULT_DAG_ID)
    )
    return OrchestratorConfig(
        mode=mode,
        airflow_base_url=base_url,
        dag_id=dag_id,
        retries=int(raw_data.get("retries", 2)),
        retry_delay_seconds=int(raw_data.get("retry_delay_seconds", 60)),
        timeout_seconds=float(raw_data.get("timeout_seconds", 30.0)),
        airflow_username=os.environ.get("NOVEL_NAME_AIRFLOW_USERNAME") or None,
        airflow_password=os.environ.get("NOVEL_NAME_AIRFLOW_PASSWORD") or None,
        airflow_token=os.environ.get("NOVEL_NAME_AIRFLOW_TOKEN") or None,
    )


def build_nn_run_conf(
    project: str,
    *,
    generate_limit: int = 300,
    verify_limit: int = 100,
    dictation_limit: int = 20,
    judge_limit: int = 25,
    top: int = 20,
    generators: list[str] | None = None,
    surfaces: list[str] | None = None,
    frame_file: Path | None = None,
    no_dictation: bool = False,
    backend: str = "heuristic",
    model: str | None = None,
    db: str | None = None,
) -> dict[str, Any]:
    """Serialize `nn run` parameters into a JSON-safe Airflow DAG run `conf` dict."""
    conf: dict[str, Any] = {
        "project": project,
        "generate_limit": generate_limit,
        "verify_limit": verify_limit,
        "dictation_limit": dictation_limit,
        "judge_limit": judge_limit,
        "top": top,
        "no_dictation": no_dictation,
        "backend": backend,
    }
    if generators:
        conf["generators"] = list(generators)
    if surfaces:
        conf["surfaces"] = list(surfaces)
    if frame_file is not None:
        conf["frame_file"] = str(Path(frame_file).expanduser().resolve())
    if model:
        conf["model"] = model
    if db:
        conf["db"] = db
    return conf


def build_nn_run_argv(
    conf: dict[str, Any],
    *,
    python_executable: str | None = None,
) -> list[str]:
    """Build an OS-agnostic `nn run --orchestrator local` argv from a DAG run conf dict."""
    project = str(conf.get("project", "")).strip()
    if not project:
        raise ValueError("Airflow DAG run conf is missing required 'project'")
    argv = [
        python_executable or sys.executable,
        "-m",
        "naming_engine.cli",
        "run",
        "--project",
        project,
        "--orchestrator",
        "local",
        "--generate-limit",
        str(conf.get("generate_limit", 300)),
        "--verify-limit",
        str(conf.get("verify_limit", 100)),
        "--dictation-limit",
        str(conf.get("dictation_limit", 20)),
        "--judge-limit",
        str(conf.get("judge_limit", 25)),
        "--top",
        str(conf.get("top", 20)),
        "--backend",
        str(conf.get("backend", "heuristic")),
        "--json",
    ]
    generators = conf.get("generators")
    if generators:
        joined = ",".join(generators) if isinstance(generators, list) else str(generators)
        argv.extend(["--generators", joined])
    surfaces = conf.get("surfaces")
    if surfaces:
        joined = ",".join(surfaces) if isinstance(surfaces, list) else str(surfaces)
        argv.extend(["--surfaces", joined])
    if conf.get("frame_file"):
        argv.extend(["--frame-file", str(conf["frame_file"])])
    if conf.get("no_dictation"):
        argv.append("--no-dictation")
    if conf.get("model"):
        argv.extend(["--model", str(conf["model"])])
    if conf.get("db"):
        argv.extend(["--db", str(conf["db"])])
    return argv


def execute_dag_conf(conf: dict[str, Any], *, python_executable: str | None = None) -> str:
    """Execute `nn run --orchestrator local` for an Airflow task and return its JSON stdout."""
    argv = build_nn_run_argv(conf, python_executable=python_executable)
    proc = subprocess.run(argv, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()[:400]
        raise RuntimeError(f"nn run failed with exit {proc.returncode}: {detail}")
    return proc.stdout


def trigger_airflow_run(
    cfg: OrchestratorConfig,
    conf: dict[str, Any],
    *,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Trigger an Airflow DAG run via the Airflow v1 REST API."""
    project = str(conf.get("project", "unknown"))
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    dag_run_id = f"nn-{project}-{stamp}"
    url = f"{cfg.airflow_base_url}/api/v1/dags/{cfg.dag_id}/dagRuns"
    headers = {"Content-Type": "application/json"}
    if cfg.airflow_token:
        headers["Authorization"] = f"Bearer {cfg.airflow_token}"
    auth = (
        (cfg.airflow_username, cfg.airflow_password)
        if cfg.airflow_username and cfg.airflow_password
        else None
    )
    body = {"dag_run_id": dag_run_id, "conf": conf}

    owns_client = client is None
    http = client or httpx.Client(timeout=cfg.timeout_seconds)
    try:
        resp = http.post(url, json=body, headers=headers, auth=auth)
        resp.raise_for_status()
        data = resp.json()
    finally:
        if owns_client:
            http.close()

    return {
        "orchestrator": "airflow",
        "dag_id": data.get("dag_id", cfg.dag_id),
        "dag_run_id": data.get("dag_run_id", dag_run_id),
        "state": data.get("state", "queued"),
        "conf": data.get("conf", conf),
        "airflow_url": f"{cfg.airflow_base_url}/dags/{cfg.dag_id}/grid",
    }


def build_airflow_dag(
    dag_id: str = DEFAULT_DAG_ID,
    *,
    retries: int = 2,
    retry_delay_seconds: int = 60,
) -> Any:
    """Build an OS-agnostic Airflow DAG that delegates straight to `nn run --orchestrator local`."""
    try:
        from airflow import DAG
        from airflow.operators.python import PythonOperator
    except ImportError as exc:
        raise RuntimeError(
            "apache-airflow is not installed; install the optional extra: "
            'pip install "novel-name[airflow]"'
        ) from exc

    def _run_task(**context: Any) -> str:
        dag_run = context.get("dag_run")
        conf = getattr(dag_run, "conf", None) or {}
        return execute_dag_conf(conf)

    dag = DAG(
        dag_id=dag_id,
        description="Run novel-name naming pipeline via nn run (single source of truth).",
        schedule=None,
        start_date=datetime(2026, 1, 1, tzinfo=UTC),
        catchup=False,
        default_args={
            "retries": retries,
            "retry_delay": timedelta(seconds=retry_delay_seconds),
        },
        tags=["novel-name", "naming"],
    )
    PythonOperator(
        task_id="run_nn_pipeline",
        python_callable=_run_task,
        dag=dag,
    )
    return dag


def render_airflow_dag_file(
    dag_id: str = DEFAULT_DAG_ID,
    *,
    retries: int = 2,
    retry_delay_seconds: int = 60,
) -> str:
    """Render a standalone OS-agnostic Airflow DAG file for any Airflow host's dags/ directory."""
    return (
        '"""Airflow DAG for novel-name (delegates to `nn run --orchestrator local`)."""\n\n'
        "from naming_engine.orchestrator import build_airflow_dag\n\n"
        f"dag = build_airflow_dag(\n"
        f"    dag_id={dag_id!r},\n"
        f"    retries={retries},\n"
        f"    retry_delay_seconds={retry_delay_seconds},\n"
        f")\n"
    )
