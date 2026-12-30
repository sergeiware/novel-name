"""Typer CLI for novel-name (CLI: nn)."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import Any

import typer
import yaml

from naming_engine import adhoc, corpora, pipeline, review_queue, stage_cache, sweep
from naming_engine.eval_suite import run_eval_suite
from naming_engine.generators import list_generators
from naming_engine.lexicon import WordNetUnavailableError
from naming_engine.mcp_server import run_stdio_server
from naming_engine.models import REVIEW_VERDICTS
from naming_engine.profiles import (
    available_profiles,
    load_profile,
    load_riff_operations,
    ranking_lens,
)
from naming_engine.quality import assess_quality
from naming_engine.ranking import evaluate_registry_gate, score_candidate_composite
from naming_engine.review_doc import (
    dictation_label,
    import_review_markdown,
    import_transcript_text,
    render_review_markdown,
)
from naming_engine.storage.adapter import StorageAdapter
from naming_engine.verifiers import list_verifiers

app = typer.Typer(
    name="nn",
    help="novel-name (CLI: nn)",
    no_args_is_help=True,
)

feedback_app = typer.Typer(
    name="feedback",
    help="Record and list verbatim naming feedback.",
    no_args_is_help=True,
)
app.add_typer(feedback_app, name="feedback")

queue_app = typer.Typer(
    name="queue",
    help="Read and answer the live-ranked review queue.",
    no_args_is_help=True,
)
app.add_typer(queue_app, name="queue")


def _storage(db: str | None, schema: str | None = None) -> StorageAdapter:
    resolved_schema = schema if schema is not None else os.environ.get("NAMING_ENGINE_DB_SCHEMA")
    adapter = StorageAdapter(db_url=db, schema=resolved_schema or None)
    adapter.init_db()
    return adapter


def _run(stage: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run a pipeline stage, turning an expected failure into a message and exit code 1."""
    try:
        return stage()
    except (ValueError, FileNotFoundError, WordNetUnavailableError) as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc


@app.command("init")
def cmd_init(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    profile: str = typer.Option(
        "oss-package", "--profile", help="Domain profile name or YAML path."
    ),
    seeds: str = typer.Option("", "--seeds", help="Comma-separated seed words."),
    description: str = typer.Option("", "--description", "-d", help="Short project brief."),
    brief_file: Path | None = typer.Option(None, "--brief-file", help="YAML/JSON brief file."),
    db: str | None = typer.Option(None, "--db", help="Database URL (SQLite or Postgres)."),
) -> None:
    """Initialize the database and register or update a naming project."""
    loaded = load_profile(profile)
    brief: dict[str, Any] = {}
    if brief_file is not None:
        brief = yaml.safe_load(brief_file.read_text(encoding="utf-8")) or {}
    if seeds:
        brief["seeds"] = [s.strip() for s in seeds.split(",") if s.strip()]
    if description:
        brief["description"] = description
    store = _storage(db)
    row = store.create_project(project, loaded.name, brief if brief or brief_file else None)
    typer.echo(
        json.dumps(
            {"project": row["slug"], "profile": row["domain_profile"], "db": store.db_url},
            indent=2,
        )
    )


@app.command("profiles")
def cmd_profiles() -> None:
    """List built-in declarative domain profiles."""
    for name in available_profiles():
        typer.echo(name)


@app.command("quality")
def cmd_quality(
    name: list[str] = typer.Option(..., "--name", help="Candidate name (repeatable)."),
    suite: str = typer.Option("", "--suite", help="Comma-separated names already in the suite."),
    profile: str | None = typer.Option(
        None, "--profile", help="Domain profile for max_syllables budget."
    ),
    max_syllables: int | None = typer.Option(
        None, "--max-syllables", help="Explicit syllable budget override."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print all scores as JSON."),
) -> None:
    """Score spelling, sound, composite breakdown, and separation from existing names."""
    anchors = [a.strip() for a in suite.split(",") if a.strip()]

    def _compute() -> dict[str, Any]:
        syl_cap = max_syllables
        if syl_cap is None:
            syl_cap = load_profile(profile).max_syllables if profile else 2
        reports = []
        for word in name:
            report = assess_quality(word, suite_anchors=anchors, max_syllables=syl_cap)
            breakdown = score_candidate_composite(
                word,
                suite_anchors=anchors,
                max_syllables=syl_cap,
            )
            reports.append(
                {
                    "name": word,
                    **asdict(report),
                    "quality_score": breakdown.quality_score,
                    "composite_score": breakdown.composite_score,
                    "composite_breakdown": breakdown.as_dict(),
                }
            )
        return {"reports": reports}

    payload = _run(_compute)
    reports = payload["reports"]
    if json_output:
        typer.echo(json.dumps(reports, indent=2))
        return
    for report in reports:
        status = "PASS" if report["passed"] else "FAIL"
        flags = ", ".join(report["flags"])
        line = (
            f"{report['name']}  {status}  {report['overall']:.2f}  "
            f"(composite {report['composite_score']:.1f}/100)"
        )
        typer.echo(f"{line}  {flags}" if flags else line)


@app.command("rank")
def cmd_rank(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    limit: int = typer.Option(25, "--limit", "-n", help="Max ranked candidates to show."),
    include_disqualified: bool = typer.Option(
        False, "--include-disqualified", help="Include registry-disqualified candidates."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print full breakdown as JSON."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Rank project candidates with a transparent 0-100 composite score breakdown."""
    payload = _run(
        lambda: pipeline.rank_project(
            _storage(db),
            project,
            limit=limit,
            include_disqualified=include_disqualified,
        )
    )
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    rows = payload["candidates"]
    if not rows:
        typer.echo(f"No ranked candidates for {project}.")
        return
    typer.echo(
        f"{'NAME':<14} {'GATE':<6} {'COMP':>6} {'QUAL':>6} {'DICT':>6} {'FEED':>6} REASONS/FLAGS"
    )
    for row in rows:
        tags = ", ".join(row["disqualify_reasons"] or row["quality_flags"])
        typer.echo(
            f"{row['name']:<14} {row['registry_gate']:<6} {row['composite_score']:>6.1f} "
            f"{row['quality_score']:>6.1f} {row['dictation_score']:>6.1f} "
            f"{row['feedback_alignment_score']:>6.1f} {tags}"
        )


@app.command("re-evaluate")
def cmd_reevaluate(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    include_reviewed: bool = typer.Option(
        False, "--include-reviewed", help="Also re-evaluate already reviewed candidates."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print JSON summary."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Re-run latest hard registry gate, quality gate, and rankings over all project candidates."""
    payload = _run(
        lambda: pipeline.reevaluate_project(
            _storage(db), project, include_reviewed=include_reviewed
        )
    )
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    typer.echo(json.dumps(payload, indent=2))


@app.command("judge")
def cmd_judge(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    name: list[str] = typer.Option([], "--name", help="Specific candidate name (repeatable)."),
    limit: int = typer.Option(25, "--limit", "-n", help="Max candidates to evaluate."),
    backend: str = typer.Option(
        "heuristic", "--backend", help="Judge backend: heuristic, openai, anthropic, gemini."
    ),
    model: str | None = typer.Option(None, "--model", help="Optional model ID override."),
    no_persist: bool = typer.Option(
        False, "--no-persist", help="Do not persist verdicts to agent_evaluations."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print verdicts as JSON."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Evaluate candidates using the outcome-driven LLM-as-Judge rubric."""
    payload = _run(
        lambda: pipeline.judge(
            _storage(db),
            project,
            names=name or None,
            limit=limit,
            backend=backend,
            model_id=model,
            persist=not no_persist,
        )
    )
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    verdicts = payload["verdicts"]
    if not verdicts:
        typer.echo(f"No candidates evaluated for {project}.")
        return
    typer.echo(f"{'NAME':<14} {'VERDICT':<8} {'SCORE':>6}  RATIONALE")
    for v in verdicts:
        label = "PASS" if v["passed"] else "REJECT"
        typer.echo(f"{v['name']:<14} {label:<8} {v['composite_score']:>6.1f}  {v['rationale']}")


@feedback_app.command("add")
def cmd_feedback_add(
    text: str = typer.Option(..., "--text", help="Verbatim feedback text."),
    project: str | None = typer.Option(None, "--project", "-p", help="Optional project slug."),
    session: str | None = typer.Option(None, "--session", help="Optional session identifier."),
    client: str | None = typer.Option(None, "--client", help="Optional client name."),
    source_ref: str | None = typer.Option(None, "--source-ref", help="Optional source reference."),
    target: str = typer.Option("global", "--target", help="Target scope (e.g. global, project)."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Record verbatim naming feedback in the database."""

    def _add() -> dict[str, Any]:
        store = _storage(db)
        proj_id = None
        scope = target
        if project:
            proj = store.get_project(project)
            if not proj:
                raise ValueError(f"Unknown project: {project}")
            proj_id = proj["id"]
            if scope == "global":
                scope = "project"
        return store.add_feedback(
            text,
            project_id=proj_id,
            session_id=session,
            client=client,
            source_ref=source_ref,
            target_scope=scope,
        )

    row = _run(_add)
    typer.echo(json.dumps(row, indent=2, default=str))


@feedback_app.command("list")
def cmd_feedback_list(
    project: str | None = typer.Option(None, "--project", "-p", help="Optional project slug."),
    limit: int = typer.Option(50, "--limit", "-n", help="Max feedback entries to show."),
    json_output: bool = typer.Option(False, "--json", help="Print entries as JSON."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """List recorded verbatim naming feedback."""

    def _list() -> dict[str, Any]:
        store = _storage(db)
        proj_id = None
        if project:
            proj = store.get_project(project)
            if not proj:
                raise ValueError(f"Unknown project: {project}")
            proj_id = proj["id"]
        return {"entries": store.list_feedback(project_id=proj_id, limit=limit)}

    payload = _run(_list)
    entries = payload["entries"]
    if json_output:
        typer.echo(json.dumps(entries, indent=2, default=str))
        return
    if not entries:
        typer.echo("No feedback recorded.")
        return
    for entry in entries:
        scope = entry.get("target_scope", "global")
        typer.echo(f"[{scope}] {entry['recorded_at']}  {entry['verbatim_text']}")


@app.command("run")
def cmd_run(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    generate_limit: int = typer.Option(
        300, "--generate-limit", help="Stage 1 generation budget (0 to skip)."
    ),
    verify_limit: int = typer.Option(
        100, "--verify-limit", help="Stage 3 collision verify budget (0 to skip)."
    ),
    dictation_limit: int = typer.Option(
        20, "--dictation-limit", help="Dictation TTS/ASR check budget (0 to skip)."
    ),
    judge_limit: int = typer.Option(
        25, "--judge-limit", help="Judge evaluation budget (0 to skip)."
    ),
    top: int = typer.Option(20, "--top", "-n", help="Top ranked candidates to display."),
    generators: str | None = typer.Option(
        None, "--generators", help="Comma-separated generator names."
    ),
    surfaces: str | None = typer.Option(
        None, "--surfaces", help="Comma-separated surfaces to verify."
    ),
    frame_file: Path | None = typer.Option(
        None, "--frame-file", help="YAML/JSON abstract frame file for Stage 1 generation."
    ),
    no_dictation: bool = typer.Option(
        False, "--no-dictation", help="Skip Piper/Whisper dictation verification."
    ),
    backend: str = typer.Option(
        "heuristic", "--backend", help="Judge backend: heuristic, openai, anthropic, gemini."
    ),
    model: str | None = typer.Option(None, "--model", help="Optional judge model override."),
    orchestrator: str | None = typer.Option(
        None,
        "--orchestrator",
        help="Execution orchestrator: local or airflow (default: config or local).",
    ),
    config_file: Path | None = typer.Option(
        None, "--config", help="Optional TOML config path for orchestrator settings."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print full pipeline result as JSON."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Push-button end-to-end naming pipeline (generate -> verify -> dictation -> judge -> rank)."""
    from naming_engine import orchestrator as orch

    orch_cfg = _run(lambda: orch.load_orchestrator_config(config_file, mode_override=orchestrator))
    gen_list = [g.strip() for g in generators.split(",") if g.strip()] if generators else None
    surf_list = [s.strip() for s in surfaces.split(",") if s.strip()] if surfaces else None
    if orch_cfg.mode == "airflow":
        conf = orch.build_nn_run_conf(
            project,
            generate_limit=generate_limit,
            verify_limit=verify_limit,
            dictation_limit=dictation_limit,
            judge_limit=judge_limit,
            top=top,
            generators=gen_list,
            surfaces=surf_list,
            frame_file=frame_file,
            no_dictation=no_dictation,
            backend=backend,
            model=model,
            db=db,
        )
        payload = _run(lambda: orch.trigger_airflow_run(orch_cfg, conf))
        if json_output:
            typer.echo(json.dumps(payload, indent=2, default=str))
            return
        typer.echo(
            f"Triggered Airflow DAG {payload['dag_id']} (run_id={payload['dag_run_id']}, "
            f"state={payload['state']}): {payload['airflow_url']}"
        )
        return

    frame = yaml.safe_load(frame_file.read_text(encoding="utf-8")) if frame_file else None
    payload = _run(
        lambda: pipeline.run_pipeline(
            _storage(db),
            project,
            generate_limit=generate_limit,
            verify_limit=verify_limit,
            dictation_limit=dictation_limit,
            judge_limit=judge_limit,
            top=top,
            generators=gen_list,
            frame=frame,
            surfaces=surf_list,
            run_dictation=not no_dictation,
            judge_backend=backend,
            judge_model=model,
        )
    )
    if json_output:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    typer.echo(
        f"Pipeline complete for {project} ({payload['profile']}): "
        f"{len(payload['candidates'])} ranked candidate(s)."
    )
    if payload["candidates"]:
        typer.echo(f"{'NAME':<14} {'GATE':<8} {'COMP':>6} {'QUAL':>6} {'DICT':>6} {'FEED':>6}")
        for c in payload["candidates"]:
            typer.echo(
                f"{c['name']:<14} {c['registry_gate']:<8} {c['composite_score']:>6.1f} "
                f"{c['quality_score']:>6.1f} {c['dictation_score']:>6.1f} "
                f"{c['feedback_alignment_score']:>6.1f}"
            )


@app.command("airflow-dag")
def cmd_airflow_dag(
    dag_id: str = typer.Option("novel_name_run", "--dag-id", help="Airflow DAG id."),
    retries: int = typer.Option(2, "--retries", help="Airflow task retry count."),
    retry_delay_seconds: int = typer.Option(
        60, "--retry-delay-seconds", help="Delay between Airflow retries in seconds."
    ),
    out: Path | None = typer.Option(
        None, "--out", help="Write the rendered DAG Python file to this path (default: stdout)."
    ),
) -> None:
    """Render an OS-agnostic Airflow DAG file that delegates to `nn run --orchestrator local`."""
    from naming_engine.orchestrator import render_airflow_dag_file

    source = render_airflow_dag_file(
        dag_id=dag_id,
        retries=retries,
        retry_delay_seconds=retry_delay_seconds,
    )
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(source, encoding="utf-8")
        typer.echo(f"Wrote Airflow DAG to {out}")
        return
    typer.echo(source, nl=False)


@app.command("check")
def cmd_check(
    names: list[str] = typer.Argument(..., help="One or more candidate names to validate."),
    profile: str = typer.Option(
        "oss-creative", "--profile", help="Domain profile for required registries and syllables."
    ),
    surfaces: str | None = typer.Option(
        None,
        "--surfaces",
        help="Comma-separated surfaces to check (e.g. pypi,crates,npm,github,homebrew,web_brand).",
    ),
    suite: str | None = typer.Option(
        None,
        "--suite",
        help="Comma-separated existing suite names to guard against close collisions.",
    ),
    dictation: bool = typer.Option(
        False, "--dictation", help="Also run live Piper+Whisper dictation checks."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print results as JSON."),
) -> None:
    """Fast configurable ad-hoc validation for specific words or batches."""
    parsed_surfaces = [s.strip() for s in surfaces.split(",") if s.strip()] if surfaces else None
    parsed_suite = [s.strip() for s in suite.split(",") if s.strip()] if suite else None
    payload = _run(
        lambda: adhoc.check_names_adhoc(
            names,
            profile=profile,
            surfaces=parsed_surfaces,
            include_dictation=dictation,
            suite_anchors=parsed_suite,
        )
    )
    if json_output:
        typer.echo(json.dumps(payload, indent=2))
        return
    checked = payload["surfaces_checked"]
    show_web_brand = "web_brand" in checked
    surf_hdr = " ".join(f"{s.upper():<9}" for s in checked if s not in ("github", "web_brand"))
    req_str = ", ".join(payload["required_surfaces"]) or "none"
    typer.echo(f"Profile: {payload['profile']} (required: {req_str})")
    brand_hdr = "  WEB BRAND" if show_web_brand else ""
    typer.echo(f"{'NAME':<14} {'GATE':<6} {'QUAL':>5}  {surf_hdr}  TOP GITHUB{brand_hdr}")
    for row in payload["results"]:
        gate = "PASS" if row["registry_gate_passed"] else "FAIL"
        surf_vals = " ".join(
            f"{row['surfaces'].get(s, '-'):<9}" for s in checked if s not in ("github", "web_brand")
        )
        gh = row.get("top_github")
        if gh and gh.get("full_name"):
            gh_str = f"{gh['full_name']} ({gh['stars']}*, {gh['pushed_at']}): {gh['description']}"
        elif gh:
            gh_str = "clear (0*)"
        else:
            gh_str = "-"
        brand_col = ""
        if show_web_brand:
            wb = row.get("top_web_brand")
            wb_status = row["surfaces"].get("web_brand", "-")
            if wb and wb.get("title"):
                wb_str = f"{wb_status} [{wb['source']}] {wb['title']}: {wb['detail']}"
            else:
                wb_str = wb_status
            brand_col = f"  |  {wb_str[:70]}"
        typer.echo(
            f"{row['name']:<14} {gate:<6} {row['quality_score']:>5.2f}  "
            f"{surf_vals}  {gh_str[:90]}{brand_col}"
        )


@app.command("eval-suite")
def cmd_eval_suite(
    case: str | None = typer.Option(None, "--case", help="Run just one named case."),
) -> None:
    """Run deterministic naming regressions and print the results as JSON."""
    payload = _run(lambda: run_eval_suite(case))
    typer.echo(json.dumps(payload, indent=2))
    if not payload["passed"]:
        raise typer.Exit(code=1)


@app.command("operations")
def cmd_operations() -> None:
    """List the named operations to ask a model for when seeding names."""
    data = load_riff_operations()
    typer.echo(data["source"]["notice"])
    for op in data["operations"]:
        typer.echo(f"{op['word']}: {op['ask']}")


@app.command("taste-rule")
def cmd_taste_rule(
    polarity: str = typer.Option("exclude", "--polarity", help="exclude or prefer."),
    rule_type: str = typer.Option(
        "exact", "--type", help="exact, prefix, suffix, regex, or anchor."
    ),
    pattern: str = typer.Option(..., "--pattern", help="Pattern, word, or regex."),
    scope: str = typer.Option("global", "--scope", help="global or project."),
    project: str | None = typer.Option(
        None, "--project", "-p", help="Project slug if scope=project."
    ),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Add a global or project-scoped taste rule."""
    store = _storage(db)
    proj_id = None
    if project:
        proj = store.get_project(project)
        if not proj:
            typer.echo(f"Unknown project: {project}", err=True)
            raise typer.Exit(code=1)
        proj_id = proj["id"]
    rule = store.add_taste_rule(
        polarity=polarity,
        rule_type=rule_type,
        pattern_or_text=pattern,
        scope=scope,
        project_id=proj_id,
    )
    typer.echo(
        json.dumps(
            {
                "id": rule.id,
                "polarity": rule.polarity,
                "type": rule.rule_type,
                "pattern": rule.pattern_or_text,
            }
        )
    )


@app.command("generate")
def cmd_generate(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    limit: int = typer.Option(500, "--limit", "-n", help="Raw candidate budget."),
    generators: str = typer.Option("", "--generators", help="Comma-separated generator overrides."),
    frame_file: Path | None = typer.Option(
        None, "--frame-file", help="Merge a YAML or JSON mapping into the project frame."
    ),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Run Stage 1 programmatic generators and Stage 2 deterministic pre-filtering."""
    names = [g.strip() for g in generators.split(",") if g.strip()]
    frame = None
    if frame_file is not None:
        try:
            frame = yaml.safe_load(frame_file.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, yaml.YAMLError) as exc:
            typer.echo(f"Could not read frame file: {frame_file}", err=True)
            raise typer.Exit(code=1) from exc
        if not isinstance(frame, dict):
            typer.echo("Frame file must contain a mapping.", err=True)
            raise typer.Exit(code=1)
    payload = _run(
        lambda: pipeline.generate(
            _storage(db), project, limit=limit, generators=names or None, frame=frame
        )
    )
    typer.echo(json.dumps(payload, indent=2))


@app.command("verify")
def cmd_verify(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    limit: int = typer.Option(100, "--limit", "-n", help="Max filtered candidates to verify."),
    surfaces: str = typer.Option("", "--surfaces", help="Comma-separated surface override."),
    skip_cache: bool = typer.Option(False, "--skip-cache", help="Bypass TTL collision cache."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Run Stage 3 async collision verification with global TTL caching."""
    names = [s.strip() for s in surfaces.split(",") if s.strip()]
    payload = _run(
        lambda: pipeline.verify(
            _storage(db), project, limit=limit, surfaces=names or None, skip_cache=skip_cache
        )
    )
    typer.echo(json.dumps(payload, indent=2))


@app.command("dictation")
def cmd_dictation(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    name: list[str] = typer.Option([], "--name", help="Name to check (repeatable)."),
    limit: int = typer.Option(10, "--limit", "-n", help="Max untested survivors to check."),
    recheck: bool = typer.Option(False, "--recheck", help="Also repeat names already checked."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Say names in ordinary sentences and check that speech-to-text writes them back.

    Exits 1 when a name could not be tested, for example without the dictation extra.
    """
    payload = _run(
        lambda: pipeline.dictation(_storage(db), project, names=name, limit=limit, recheck=recheck)
    )
    typer.echo(json.dumps(payload, indent=2))
    if payload["outcomes"].get("not_tested"):
        raise typer.Exit(code=1)


@app.command("survivors")
def cmd_survivors(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    limit: int = typer.Option(25, "--limit", "-n", help="Max survivors to show."),
    include_skipped: bool = typer.Option(False, "--include-skipped", help="Include batch_skipped."),
    include_disqualified: bool = typer.Option(
        False, "--include-disqualified", help="Include registry-disqualified candidates."
    ),
    fmt: str = typer.Option("table", "--format", help="table or json."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """List verified collision-free (and soft-collision) survivors."""
    store = _storage(db)
    proj = store.get_project(project)
    if not proj:
        typer.echo(f"Unknown project: {project}", err=True)
        raise typer.Exit(code=1)
    brief = proj["brief_json"] or {}
    profile = load_profile(proj["domain_profile"], overrides=brief.get("profile_overrides"))
    raw_rows = store.get_survivors(proj["id"], limit=None, include_skipped=include_skipped)
    rows: list[dict[str, Any]] = []
    for row in raw_rows:
        gate = evaluate_registry_gate(row.get("collisions"), profile.required_surfaces)
        row["registry_gate_passed"] = gate.passed
        row["disqualify_reasons"] = gate.disqualify_reasons
        if not gate.passed and not include_disqualified:
            continue
        rows.append(row)
    rows = rows[:limit]
    if fmt == "json":
        payload = [
            {
                "name": r["name"],
                "status": r["stage_status"],
                "rank_score": r["rank_score"],
                "relevance": r["relevance"],
                "phonetic_score": r["phonetic_score"],
                "registry_gate_passed": r["registry_gate_passed"],
                "disqualify_reasons": r["disqualify_reasons"],
                "dictation": r["dictation"],
                "ready_for_review": r["ready_for_review"],
                "generator": r["generator_name"],
                "meta": r["generation_meta"],
                "collisions": r["collisions"],
            }
            for r in rows
        ]
        typer.echo(json.dumps(payload, indent=2))
        return
    if not rows:
        typer.echo(f"No verified survivors for {project}.")
        return
    typer.echo(f"{'NAME':<14} {'STATUS':<15} {'RANK':>6} {'DICTATION':<16} {'GEN':<22} SURFACES")
    for r in rows:
        surfaces = ", ".join(
            f"{s}={info['status']}" for s, info in sorted((r.get("collisions") or {}).items())
        )
        score = f"{r['rank_score']:.2f}" if r["rank_score"] is not None else "-"
        typer.echo(
            f"{r['name']:<14} {r['stage_status']:<15} {score:>6} "
            f"{dictation_label(r['dictation']):<16} {r['generator_name']:<22} {surfaces}"
        )


@app.command("review")
def cmd_review(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    name: str = typer.Option(..., "--name", help="Candidate name."),
    verdict: str = typer.Option(..., "--verdict", help=", ".join(REVIEW_VERDICTS)),
    tag: list[str] = typer.Option([], "--tag", help="Structured reason tag (repeatable)."),
    note: str = typer.Option("", "--note", help="Free-text feedback note."),
    batch_id: str | None = typer.Option(None, "--batch-id", help="Optional batch identifier."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Record a human review verdict for a candidate."""
    store = _storage(db)
    proj = store.get_project(project)
    if not proj:
        typer.echo(f"Unknown project: {project}", err=True)
        raise typer.Exit(code=1)
    rec = store.record_review(
        proj["id"],
        name,
        verdict,
        reason_tags=tag,
        feedback_note=note,
        batch_id=batch_id,
    )
    typer.echo(
        json.dumps(
            {
                "project": project,
                "name": rec["name"],
                "verdict": rec["verdict"],
                "reason_tags": rec["reason_tags"],
                "feedback_note": rec["feedback_note"],
            }
        )
    )


@app.command("import-history")
def cmd_import_history(
    file: Path = typer.Option(..., "--file", "-f", help="YAML or JSON history seed file."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Import global taste rules, projects, and historical review verdicts from YAML/JSON."""
    store = _storage(db)
    data = yaml.safe_load(file.read_text(encoding="utf-8")) or {}
    rules_added = 0
    for rule in data.get("global_taste_rules") or []:
        store.add_taste_rule(
            polarity=rule["polarity"],
            rule_type=rule["rule_type"],
            pattern_or_text=rule["pattern_or_text"],
            scope="global",
        )
        rules_added += 1

    projects_loaded = 0
    reviews_added = 0
    for proj_spec in data.get("projects") or []:
        proj = store.create_project(
            slug=proj_spec["slug"],
            domain_profile=proj_spec.get("domain_profile", "oss-package"),
            brief=dict(proj_spec.get("brief") or {}),
            status=proj_spec.get("status", "active"),
        )
        projects_loaded += 1
        for rule in proj_spec.get("taste_rules") or []:
            store.add_taste_rule(
                polarity=rule["polarity"],
                rule_type=rule["rule_type"],
                pattern_or_text=rule["pattern_or_text"],
                scope="project",
                project_id=proj["id"],
            )
            rules_added += 1
        for rev in proj_spec.get("reviews") or []:
            store.record_review(
                proj["id"],
                rev["name"],
                rev["verdict"],
                reason_tags=list(rev.get("reason_tags") or []),
                feedback_note=str(rev.get("feedback_note") or ""),
                batch_id=rev.get("batch_id"),
            )
            reviews_added += 1

    typer.echo(
        json.dumps(
            {
                "projects": projects_loaded,
                "taste_rules": rules_added,
                "reviews": reviews_added,
            },
            indent=2,
        )
    )


@app.command("evaluate")
def cmd_evaluate(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    name: str = typer.Option(..., "--name", help="Candidate name."),
    model: str = typer.Option(..., "--model", help="Evaluator identifier."),
    score: float = typer.Option(..., "--score", help="Composite evaluation score."),
    rationale: str = typer.Option(..., "--rationale", help="Explain why the name fits the brief."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Record a scored evaluation and its reasoning for an existing candidate."""
    store = _storage(db)
    proj = store.get_project(project)
    if not proj:
        typer.echo(f"Unknown project: {project}", err=True)
        raise typer.Exit(code=1)
    candidate = store.get_candidate_by_name(proj["id"], name)
    if not candidate:
        typer.echo(f"Unknown candidate: {name}", err=True)
        raise typer.Exit(code=1)
    try:
        evaluation_id = store.record_evaluation(candidate["id"], model, score, {}, rationale)
    except ValueError as exc:
        typer.echo(str(exc), err=True)
        raise typer.Exit(code=1) from exc
    typer.echo(json.dumps({"name": candidate["name"], "evaluation_id": evaluation_id}))


@app.command("export")
def cmd_export(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    limit: int = typer.Option(50, "--limit", "-n", help="Max survivors to include."),
    fmt: str = typer.Option("json", "--format", help="json or review-md."),
    require_reasoning: bool = typer.Option(
        False,
        "--require-reasoning",
        help="Fail a review-md export if any candidate lacks reasoning.",
    ),
    include_disqualified: bool = typer.Option(
        False,
        "--include-disqualified",
        help="Include registry-disqualified candidates in export.",
    ),
    output: Path | None = typer.Option(None, "--output", "-o", help="Write output to path."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Export verified survivors and calibrated taste context for agentic scoring."""
    store = _storage(db)
    proj = store.get_project(project)
    if not proj:
        typer.echo(f"Unknown project: {project}", err=True)
        raise typer.Exit(code=1)
    brief = proj["brief_json"] or {}
    profile = load_profile(proj["domain_profile"], overrides=brief.get("profile_overrides"))
    held_back = 0
    every = store.get_survivors(proj["id"], limit=None)
    gated: list[dict[str, Any]] = []
    for row in every:
        gate = evaluate_registry_gate(row.get("collisions"), profile.required_surfaces)
        row["registry_gate_passed"] = gate.passed
        row["disqualify_reasons"] = gate.disqualify_reasons
        if not gate.passed and not include_disqualified:
            continue
        gated.append(row)
    if fmt == "review-md":
        # People only see names that passed dictation.
        ready = [s for s in gated if s["ready_for_review"]]
        held_back = len(gated) - len(ready)
        survivors = ready[:limit]
    else:
        survivors = gated[:limit]
    rules = store.get_taste_rules(proj["id"])
    reviews = store.list_reviews(proj["id"])
    payload = {
        "project": {
            "slug": proj["slug"],
            "domain_profile": proj["domain_profile"],
            "required_surfaces": profile.required_surfaces,
            "max_syllables": profile.max_syllables,
            "brief": proj["brief_json"],
            "counts": store.project_counts(proj["id"]),
        },
        "taste_context": {
            "rules": [
                {
                    "scope": r.scope,
                    "polarity": r.polarity,
                    "rule_type": r.rule_type,
                    "pattern_or_text": r.pattern_or_text,
                }
                for r in rules
            ],
            "liked_and_locked": [
                {
                    "name": r["name"],
                    "verdict": r["verdict"],
                    "note": r["feedback_note"],
                }
                for r in reviews
                if r["verdict"] in ("liked", "shortlisted", "locked")
            ],
            "recent_rejections": [
                {
                    "name": r["name"],
                    "reason_tags": r["reason_tags"],
                    "note": r["feedback_note"],
                }
                for r in reviews
                if r["verdict"] == "rejected"
            ][:40],
        },
        "ranking_lens": ranking_lens(),
        "survivors": [
            {
                "name": s["name"],
                "stage_status": s["stage_status"],
                "rank_score": s["rank_score"],
                "relevance": s["relevance"],
                "phonetic_score": s["phonetic_score"],
                "registry_gate_passed": s["registry_gate_passed"],
                "disqualify_reasons": s["disqualify_reasons"],
                "dictation": s["dictation"],
                "ready_for_review": s["ready_for_review"],
                "generator_name": s["generator_name"],
                "generation_meta": s["generation_meta"],
                "collisions": s["collisions"],
            }
            for s in survivors
        ],
    }
    if fmt == "review-md":
        rationales = store.get_candidate_rationales([row["id"] for row in survivors])
        for row in survivors:
            row["evaluation_rationale"] = rationales.get(row["id"])
        try:
            text = render_review_markdown(
                proj,
                survivors,
                rules,
                reviews,
                held_back=held_back,
                require_reasoning=require_reasoning,
                profile=profile,
                include_disqualified=include_disqualified,
            )
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(code=1) from exc
    else:
        text = json.dumps(payload, indent=2, default=str)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
        note = f" ({held_back} held back without a dictation pass)" if held_back else ""
        typer.echo(f"Exported {len(survivors)} survivors to {output}{note}")
    else:
        typer.echo(text)


@app.command("import-review")
def cmd_import_review(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    file: Path = typer.Option(..., "--file", "-f", help="Markdown Naming Review Doc path."),
    batch_id: str | None = typer.Option(None, "--batch-id", help="Optional batch id."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Import Verdict and Feedback columns from a Markdown Naming Review Doc."""
    store = _storage(db)
    proj = store.get_project(project)
    if not proj:
        typer.echo(f"Unknown project: {project}", err=True)
        raise typer.Exit(code=1)
    count = import_review_markdown(
        store, proj["id"], file.read_text(encoding="utf-8"), batch_id=batch_id
    )
    typer.echo(json.dumps({"project": project, "reviews_imported": count}, indent=2))


@app.command("import-transcript")
def cmd_import_transcript(
    file: Path = typer.Option(..., "--file", "-f", help="Naming transcript markdown/text path."),
    project: str | None = typer.Option(None, "--project", "-p", help="Optional project slug."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Ingest taste rules and verdicts from a prior naming transcript."""
    store = _storage(db)
    proj_id = None
    if project:
        proj = store.get_project(project)
        if not proj:
            typer.echo(f"Unknown project: {project}", err=True)
            raise typer.Exit(code=1)
        proj_id = proj["id"]
    summary = import_transcript_text(store, proj_id, file.read_text(encoding="utf-8"))
    typer.echo(json.dumps(summary, indent=2))


@app.command("plugins")
def cmd_plugins() -> None:
    """List built-in and entry-point registered generators, verifiers, and domain profiles."""
    payload = {
        "generators": sorted(list_generators().keys()),
        "verifiers": sorted(list_verifiers().keys()),
        "profiles": available_profiles(),
    }
    typer.echo(json.dumps(payload, indent=2))


@app.command("sync-indexes")
def cmd_sync_indexes(
    force: bool = typer.Option(
        False, "--force", help="Force refresh even if daily snapshot is fresh."
    ),
    no_crates: bool = typer.Option(False, "--no-crates", help="Skip crates.io index snapshot."),
    no_frequency: bool = typer.Option(
        False, "--no-frequency", help="Skip English frequency snapshot."
    ),
    cache_dir: Path | None = typer.Option(
        None, "--cache-dir", help="Override local snapshot cache dir."
    ),
) -> None:
    """Refresh daily local registry snapshots (PyPI /simple/, crates.io, Homebrew, frequency)."""
    payload = _run(
        lambda: sweep.sync_local_indexes(
            cache_dir=cache_dir,
            force=force,
            include_crates=not no_crates,
            include_frequency=not no_frequency,
        )
    )
    typer.echo(json.dumps(payload, indent=2))


@app.command("sweep")
def cmd_sweep(
    project: str = typer.Option(
        ..., "--project", "-p", help="Project slug (auto-created if missing)."
    ),
    profile: str = typer.Option(
        "oss-creative", "--profile", help="Domain profile when creating a project."
    ),
    verify_limit: int = typer.Option(
        60, "--verify-limit", help="Max local survivors to network-verify per run."
    ),
    target_survivors: int = typer.Option(
        20, "--target-survivors", "-n", help="Max verified survivors to return."
    ),
    max_words: int | None = typer.Option(
        None, "--max-words", help="Max corpus words to scan in this run."
    ),
    max_length: int = typer.Option(7, "--max-length", help="Maximum character length (hard gate)."),
    max_syllables: int | None = typer.Option(
        None, "--max-syllables", help="Maximum syllable count (hard gate; default from profile)."
    ),
    owned_names_file: Path | None = typer.Option(
        None, "--owned-names-file", help="Private local file listing owned names to avoid."
    ),
    words_file: Path | None = typer.Option(
        None, "--words-file", help="Optional fixed word list file (one word per line)."
    ),
    surfaces: str | None = typer.Option(
        None, "--surfaces", help="Comma-separated verification surfaces override."
    ),
    reset_cursor: bool = typer.Option(
        False, "--reset-cursor", help="Restart sweep from corpus index 0."
    ),
    no_sync_indexes: bool = typer.Option(
        False,
        "--no-sync-indexes",
        help="Use existing local snapshots without refreshing over network.",
    ),
    no_dictation: bool = typer.Option(
        False, "--no-dictation", help="Skip Piper/Whisper dictation verification."
    ),
    meaning_judge: str = typer.Option(
        "none",
        "--meaning-judge",
        help="Batched model judge backend: none, codex, or codex-compare.",
    ),
    include_coined: bool = typer.Option(
        False,
        "--include-coined/--no-include-coined",
        help="Include two-root coined blends alongside real lexicon words.",
    ),
    hold_for_review: bool = typer.Option(
        False,
        "--hold/--no-hold",
        help="Stage survivors as held_for_review until top-30 review passes.",
    ),
    min_embedding_score: float = typer.Option(
        25.0, "--min-embedding-score", help="Minimum local meaning-fit embedding score (0-100)."
    ),
    min_judge_score: float = typer.Option(
        65.0, "--min-judge-score", help="Minimum batched model judge score (0-100)."
    ),
    cache_dir: Path | None = typer.Option(
        None, "--cache-dir", help="Override local snapshot cache dir."
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Print full sweep report and receipts as JSON."
    ),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name."),
) -> None:
    """Resumable industrial sweep over 50k+ words with snapshots, gates, and receipts."""
    words_override = (
        [
            line.strip()
            for line in words_file.read_text(encoding="utf-8").splitlines()
            if line.strip()
        ]
        if words_file is not None
        else None
    )
    surf_list = [s.strip() for s in surfaces.split(",") if s.strip()] if surfaces else None
    payload = _run(
        lambda: sweep.run_industrial_sweep(
            _storage(db, schema=schema),
            project,
            profile_name=profile,
            words_override=words_override,
            cache_dir=cache_dir,
            sync_indexes=not no_sync_indexes,
            verify_batch_limit=verify_limit,
            target_survivors=target_survivors,
            max_words_per_run=max_words,
            reset_cursor=reset_cursor,
            include_coined=include_coined,
            hold_for_review=hold_for_review,
            surfaces=surf_list,
            run_dictation=not no_dictation,
            min_embedding_score=min_embedding_score,
            meaning_judge=meaning_judge,
            min_judge_score=min_judge_score,
            max_length=max_length,
            max_syllables=max_syllables,
            owned_names_file=owned_names_file,
        )
    )
    if json_output:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    cur = payload["cursor"]
    typer.echo(
        f"Sweep for {project} ({payload['profile']}): scanned {payload['scanned']} "
        f"(cursor {cur['start']}..{cur['end']}/{cur['corpus_size']}), "
        f"local={payload['local_survivors']}, verified={len(payload['survivors'])}."
    )
    if payload["survivors"]:
        typer.echo(f"{'NAME':<14} {'COMP':>6} {'QUAL':>6} {'DICT':>6}  RECEIPT SURFACES")
        for s in payload["survivors"]:
            ver = s["receipt"]["stages"]["verification"]
            surf_summary = ", ".join(f"{k}={v['status']}" for k, v in ver.items())
            typer.echo(
                f"{s['name']:<14} {s['composite_score']:>6.1f} {s['quality_score']:>6.1f} "
                f"{s['dictation_score']:>6.1f}  {surf_summary}"
            )


@app.command("judge-meaning")
def cmd_judge_meaning(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    judge: str = typer.Option("codex", "--judge", help="Model judge backend: codex or none."),
    min_embedding_score: float = typer.Option(
        20.0, "--min-embedding-score", help="Minimum local embedding score."
    ),
    min_judge_score: float = typer.Option(
        65.0, "--min-judge-score", help="Minimum model judge score (0-100)."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print structured JSON."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name."),
) -> None:
    """Run local gates + meaning-fit judge over existing verified candidates."""
    payload = _run(
        lambda: sweep.judge_existing_candidates(
            _storage(db, schema=schema),
            project,
            min_embedding_score=min_embedding_score,
            meaning_judge=judge,
            min_judge_score=min_judge_score,
        )
    )
    if json_output:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    typer.echo(
        f"Meaning judge for {project}: entered={payload['entered']}, "
        f"after_local={payload['after_local_gates']}, after_emb={payload['after_embedding']}, "
        f"passed={payload['passed_count']} ({payload['elapsed_seconds']}s)."
    )


@app.command("promote-held")
def cmd_promote_held(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    names: str | None = typer.Option(
        None, "--names", help="Optional comma-separated subset of held names to promote."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print structured JSON."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name."),
) -> None:
    """Promote vetted held_for_review candidates into the live review queue."""
    name_list = [n.strip() for n in names.split(",") if n.strip()] if names else None
    payload = _run(
        lambda: sweep.promote_held_candidates(_storage(db, schema=schema), project, names=name_list)
    )
    if json_output:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    typer.echo(f"Promoted {payload['promoted_count']} held candidate(s) for {project}.")


@app.command("verified-survivors")
def cmd_verified_survivors(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    limit: int = typer.Option(25, "--limit", "-n", help="Max verified survivors to display."),
    max_length: int = typer.Option(7, "--max-length", help="Maximum character length."),
    owned_names_file: Path | None = typer.Option(
        None, "--owned-names-file", help="Private local file listing owned names to avoid."
    ),
    no_dictation: bool = typer.Option(
        False, "--no-dictation", help="Do not require dictation pass."
    ),
    json_output: bool = typer.Option(
        False, "--json", help="Print survivors with full receipts as JSON."
    ),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """List only candidates that passed every pipeline stage, each with its stage receipt."""
    owned = sweep.load_owned_names(owned_names_file)
    payload = _run(
        lambda: sweep.build_verified_survivors(
            _storage(db),
            project,
            limit=limit,
            require_dictation=not no_dictation,
            max_length=max_length,
            owned_names=owned,
        )
    )
    if json_output:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    typer.echo(
        f"Verified survivors for {project} ({payload['profile']}): "
        f"{len(payload['survivors'])} passed, {payload['excluded_count']} excluded."
    )
    for s in payload["survivors"]:
        ver = s["receipt"]["stages"]["verification"]
        surf_summary = ", ".join(f"{k}={v['status']}" for k, v in ver.items())
        typer.echo(f"  {s['name']:<14} score={s['composite_score']:.1f}  [{surf_summary}]")


@app.command("mcp")
def cmd_mcp(
    db: str | None = typer.Option(None, "--db", help="Database URL (SQLite or Postgres)."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name (e.g. naming)."),
) -> None:
    """Run the stdio JSON-RPC MCP server for Stage 4/5 agentic review."""
    store = _storage(db, schema=schema)
    run_stdio_server(store)


@queue_app.command("next")
def cmd_queue_next(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    limit: int = typer.Option(20, "--limit", "-n", help="Number of waiting names to show."),
    include_filtered: bool = typer.Option(
        False, "--include-filtered", help="Include unverified filtered candidates."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print structured JSON."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name."),
) -> None:
    """List the top waiting candidates in live-ranked order."""
    store = _storage(db, schema=schema)
    data = _run(
        lambda: review_queue.get_ranked_queue(
            store, project, limit=limit, include_filtered=include_filtered
        )
    )
    if json_output:
        typer.echo(json.dumps(data, indent=2, default=str))
        return
    stats = data["stats"]
    typer.echo(
        f"[{project}] checked={stats['checked_count']} waiting={stats['waiting_count']} "
        f"survivors/hr={stats['survivors_per_hour']} liked={stats['liked_share']}% "
        f"model={stats['model']['status']}"
    )
    for item in data["queue"]:
        typer.echo(
            f"  #{item['rank']:>2}  {item['name']:<16} score={item['queue_score']:>5.1f}  "
            f"status={item['stage_status']}  {item['meaning'][:60]}"
        )


@queue_app.command("answer")
def cmd_queue_answer(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    name: str = typer.Option(..., "--name", help="Candidate name."),
    action: str = typer.Option(..., "--action", "-a", help="like, maybe, or no."),
    reason: list[str] = typer.Option([], "--reason", "-r", help="Reason tag (repeatable)."),
    note: str = typer.Option("", "--note", help="Optional free-text feedback note."),
    json_output: bool = typer.Option(False, "--json", help="Print structured JSON."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name."),
) -> None:
    """Record a review answer immediately and re-rank the remaining queue."""
    store = _storage(db, schema=schema)
    data = _run(
        lambda: review_queue.submit_answer(
            store,
            project,
            name=name,
            action=action,
            reason_tags=reason,
            feedback_note=note,
            limit=20,
        )
    )
    if json_output:
        typer.echo(json.dumps(data, indent=2, default=str))
        return
    rec = data["recorded"]
    typer.echo(
        f"Recorded {rec['name']} -> {rec['verdict']} (waiting={data['stats']['waiting_count']}, "
        f"re-ranked={data['moved_count']})"
    )


@queue_app.command("status")
def cmd_queue_status(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    json_output: bool = typer.Option(False, "--json", help="Print structured JSON."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name."),
) -> None:
    """Show queue health and online calibration status."""
    store = _storage(db, schema=schema)
    data = _run(lambda: review_queue.get_ranked_queue(store, project, limit=1))
    if json_output:
        typer.echo(json.dumps(data["stats"], indent=2, default=str))
        return
    s = data["stats"]
    typer.echo(
        f"checked={s['checked_count']} waiting={s['waiting_count']} "
        f"survivors/hr={s['survivors_per_hour']} liked={s['liked_share']}% "
        f"(recent20={s['recent_liked_share']}%) model={s['model']['status']}"
    )


@app.command("sync-corpora")
def cmd_sync_corpora(
    sources: str | None = typer.Option(
        None,
        "--sources",
        help=(
            "Comma-separated sources (e.g. oewn,wikipedia:glossary,"
            "kaikki:it,kaikki:la,kaikki:ja,coined)."
        ),
    ),
    languages: str | None = typer.Option(
        None,
        "--languages",
        help="Shortcut: comma-separated Kaikki language codes (e.g. it,la,el,ja,es,fr,de,fi,en).",
    ),
    glossary_limit: int = typer.Option(
        50, "--glossary-limit", help="Max Wikipedia Glossary of * pages to sync."
    ),
    dump_dir: Path | None = typer.Option(
        None,
        "--dump-dir",
        help="Raw dump directory (default: /mnt/data4t/novel-name-corpora or ~/.cache).",
    ),
    cache_dir: Path | None = typer.Option(
        None, "--cache-dir", help="Local registry snapshot cache directory."
    ),
    min_length: int = typer.Option(4, "--min-length", help="Minimum word length."),
    max_length: int = typer.Option(9, "--max-length", help="Maximum word length."),
    max_syllables: int = typer.Option(2, "--max-syllables", help="Maximum syllable count."),
    skip_registry_filter: bool = typer.Option(
        False, "--skip-registry-filter", help="Skip O(1) local registry snapshot filtering."
    ),
    max_per_source: int | None = typer.Option(
        None, "--max-per-source", help="Optional raw item cap per source."
    ),
    force: bool = typer.Option(
        False, "--force", help="Re-download raw dumps even if already cached on disk."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print full sync report as JSON."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name."),
) -> None:
    """Ingest open lexical datasets into the shared lexical_corpus table with bulk pre-filtering."""
    parsed_sources: list[str] | None = None
    if sources:
        parsed_sources = [s.strip() for s in sources.split(",") if s.strip()]
    elif languages:
        parsed_sources = [
            "oewn",
            "wikipedia:glossary",
            *(f"kaikki:{lang.strip().lower()}" for lang in languages.split(",") if lang.strip()),
            "coined",
        ]
    store = _storage(db, schema=schema)
    payload = _run(
        lambda: corpora.sync_corpora(
            store,
            sources=parsed_sources,
            dump_dir=dump_dir,
            cache_dir=cache_dir,
            glossary_limit=glossary_limit,
            min_length=min_length,
            max_length=max_length,
            max_syllables=max_syllables,
            skip_registry_filter=skip_registry_filter,
            max_per_source=max_per_source,
            force_download=force,
        )
    )
    if json_output:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    st = payload["stages"]
    dump_mb = payload["dump_bytes"] / (1024 * 1024)
    typer.echo(f"Dump dir: {payload['dump_dir']} ({dump_mb:.1f} MiB)")
    typer.echo(
        f"Stages: raw_in={st['raw_in']} -> registry_ok={st['after_registry_filter']} "
        f"(dropped {st['dropped_registry']}) -> length_sound_ok={st['after_length_sound_filter']} "
        f"(dropped {st['dropped_length_sound']}) -> stored={st['stored_rows']}"
    )
    for src in payload["sources"]:
        src_mb = src["dump_bytes"] / (1024 * 1024)
        typer.echo(
            f"  {src['source']:<20} lang={src['language']:<5} license={src['license']:<12} "
            f"raw={src['raw_in']:<7} reg_ok={src['after_registry_filter']:<7} "
            f"stored={src['stored_rows']:<7} dump={src_mb:.1f} MiB"
        )


@app.command("corpora-status")
def cmd_corpora_status(
    json_output: bool = typer.Option(False, "--json", help="Print status as JSON."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name."),
) -> None:
    """Show synced lexical_corpus counts, sources, licences, and dump sizes."""
    store = _storage(db, schema=schema)
    payload = {
        "summary": store.lexical_corpus_summary(),
        "sources": store.list_corpus_sources(),
    }
    if json_output:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    summary = payload["summary"]
    typer.echo(
        f"lexical_corpus: {summary['total_rows']} rows ({summary['distinct_words']} distinct words)"
    )
    for src in payload["sources"]:
        mb = int(src.get("dump_bytes") or 0) / (1024 * 1024)
        typer.echo(
            f"  {src['source']:<20} lang={src['language']:<5} license={src['license']:<12} "
            f"raw={src['raw_count']:<7} kept={src['kept_count']:<7} dump={mb:.1f} MiB"
        )


@app.command("invalidate")
def cmd_invalidate(
    stage: str = typer.Option(
        ...,
        "--stage",
        "-s",
        help=(
            "Stage to invalidate: phonetic_quality, meaning_fit, registry_tier1, "
            "registry_tier2, web_brand, dictation, or ranking."
        ),
    ),
    project: str | None = typer.Option(
        None, "--project", "-p", help="Project slug (required for project-scoped stages)."
    ),
    name: list[str] = typer.Option(
        [], "--name", help="Optional candidate name(s) to invalidate (repeatable)."
    ),
    reason: str = typer.Option("", "--reason", help="Why this stage is being invalidated."),
    json_output: bool = typer.Option(False, "--json", help="Print JSON report."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name."),
) -> None:
    """Selectively mark one pipeline stage stale without invalidating valid stages."""
    store = _storage(db, schema=schema)
    payload = _run(
        lambda: stage_cache.invalidate_stage(
            store,
            stage,
            project_slug=project,
            names=name or None,
            reason=reason,
        )
    )
    if json_output:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    typer.echo(
        f"Invalidated stage={payload['stage']} ({payload['scope']}) "
        f"count={payload['invalidated_count']} reason={payload['reason']}"
    )


@app.command("stages-status")
def cmd_stages_status(
    project: str | None = typer.Option(None, "--project", "-p", help="Optional project slug."),
    json_output: bool = typer.Option(False, "--json", help="Print JSON status."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name."),
) -> None:
    """Show per-stage versioned checkpoint counts (valid, stale, version mismatch, expired)."""
    store = _storage(db, schema=schema)
    payload = _run(lambda: stage_cache.stages_status(store, project_slug=project))
    if json_output:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    typer.echo(f"Stage checkpoints (project={payload['project'] or 'all'}):")
    for st_name, info in payload["stages"].items():
        typer.echo(
            f"  {st_name:<18} ver={info['current_version']:<12} "
            f"valid={info['valid']:<6} stale={info['stale']:<5} "
            f"mismatch={info['version_mismatch']:<5} expired={info['expired']:<5}"
        )


@app.command("recompute-stale")
def cmd_recompute_stale(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    stage: list[str] = typer.Option(
        [], "--stage", "-s", help="Specific stage(s) to recompute (repeatable)."
    ),
    limit: int = typer.Option(60, "--limit", "-n", help="Max stale candidates per stage."),
    meaning_judge: str = typer.Option(
        "none", "--meaning-judge", help="Meaning judge backend: none or codex."
    ),
    json_output: bool = typer.Option(False, "--json", help="Print JSON summary."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name."),
) -> None:
    """Recompute only stale, expired, or version-mismatched stages while reusing valid stages."""
    store = _storage(db, schema=schema)
    payload = _run(
        lambda: stage_cache.recompute_stale_stages(
            store,
            project,
            stages=stage or None,
            limit=limit,
            meaning_judge=meaning_judge,
        )
    )
    if json_output:
        typer.echo(json.dumps(payload, indent=2, default=str))
        return
    typer.echo(
        f"Recomputed stale stages for {project} (candidates={payload['checked_candidates']}):"
    )
    for st_name in payload["recomputed_by_stage"]:
        typer.echo(
            f"  {st_name:<18} reused={payload['reused_by_stage'][st_name]:<6} "
            f"recomputed={payload['recomputed_by_stage'][st_name]:<6}"
        )


@app.command("serve")
def cmd_serve(
    host: str = typer.Option("127.0.0.1", "--host", help="Bind host (private/loopback only)."),
    port: int = typer.Option(8525, "--port", help="Bind port."),
    demo: bool = typer.Option(False, "--demo", help="Use a disposable review database."),
    project: str | None = typer.Option(None, "--project", "-p", help="Default project for loop."),
    with_loop: bool = typer.Option(
        False, "--with-loop", help="Run the continuous background sweep loop alongside the web UI."
    ),
    min_buffer: int = typer.Option(80, "--min-buffer", help="Minimum waiting survivors target."),
    interval: float = typer.Option(
        120.0, "--interval", help="Sweep loop check interval (seconds)."
    ),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name."),
) -> None:
    """Serve the live-ranked review queue web page and API."""
    from tempfile import TemporaryDirectory

    try:
        from review_app.server import demo_store, serve
    except ImportError as exc:
        raise typer.BadParameter("Install the review app: uv sync --project apps/review") from exc
    if demo and (db or schema or with_loop):
        raise typer.BadParameter("--demo cannot use --db, --schema, or --with-loop")
    options = dict(
        host=host,
        port=port,
        project_slug=project,
        with_loop=with_loop,
        min_buffer=min_buffer,
        interval_seconds=interval,
    )
    if demo:
        with TemporaryDirectory(prefix="review-demo-") as directory:
            serve(demo_store(Path(directory)), **options)
    else:
        serve(_storage(db, schema=schema), **options)


if __name__ == "__main__":
    app()
