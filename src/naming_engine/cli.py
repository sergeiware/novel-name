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

from naming_engine import pipeline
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
from naming_engine.quality import score_candidate_quality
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


def _storage(db: str | None, schema: str | None = None) -> StorageAdapter:
    resolved_schema = schema if schema is not None else os.environ.get("NAMING_ENGINE_DB_SCHEMA")
    adapter = StorageAdapter(db_url=db, schema=resolved_schema or None)
    adapter.init_db()
    return adapter


def _run(stage: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    """Run a pipeline stage, turning an expected failure into a message and exit code 1."""
    try:
        return stage()
    except (ValueError, WordNetUnavailableError) as exc:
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
    json_output: bool = typer.Option(False, "--json", help="Print all scores as JSON."),
) -> None:
    """Score spelling, sound, and separation from existing names."""
    anchors = suite.split(",")
    payload = _run(
        lambda: {
            "reports": [
                {"name": word, **asdict(score_candidate_quality(word, suite_anchors=anchors))}
                for word in name
            ]
        }
    )
    reports = payload["reports"]
    if json_output:
        typer.echo(json.dumps(reports, indent=2))
        return
    for report in reports:
        status = "PASS" if report["passed"] else "FAIL"
        flags = ", ".join(report["flags"])
        line = f"{report['name']}  {status}  {report['overall']:.2f}"
        typer.echo(f"{line}  {flags}" if flags else line)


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
    fmt: str = typer.Option("table", "--format", help="table or json."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """List verified collision-free (and soft-collision) survivors."""
    store = _storage(db)
    proj = store.get_project(project)
    if not proj:
        typer.echo(f"Unknown project: {project}", err=True)
        raise typer.Exit(code=1)
    rows = store.get_survivors(proj["id"], limit=limit, include_skipped=include_skipped)
    if fmt == "json":
        payload = [
            {
                "name": r["name"],
                "status": r["stage_status"],
                "rank_score": r["rank_score"],
                "relevance": r["relevance"],
                "phonetic_score": r["phonetic_score"],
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
    output: Path | None = typer.Option(None, "--output", "-o", help="Write output to path."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Export verified survivors and calibrated taste context for agentic scoring."""
    store = _storage(db)
    proj = store.get_project(project)
    if not proj:
        typer.echo(f"Unknown project: {project}", err=True)
        raise typer.Exit(code=1)
    held_back = 0
    if fmt == "review-md":
        # People only see names that passed dictation.
        every = store.get_survivors(proj["id"], limit=None)
        ready = [s for s in every if s["ready_for_review"]]
        held_back = len(every) - len(ready)
        survivors = ready[:limit]
    else:
        survivors = store.get_survivors(proj["id"], limit=limit)
    rules = store.get_taste_rules(proj["id"])
    reviews = store.list_reviews(proj["id"])
    payload = {
        "project": {
            "slug": proj["slug"],
            "domain_profile": proj["domain_profile"],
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


@app.command("mcp")
def cmd_mcp(
    db: str | None = typer.Option(None, "--db", help="Database URL (SQLite or Postgres)."),
    schema: str | None = typer.Option(None, "--schema", help="Postgres schema name (e.g. naming)."),
) -> None:
    """Run the stdio JSON-RPC MCP server for Stage 4/5 agentic review."""
    store = _storage(db, schema=schema)
    run_stdio_server(store)


if __name__ == "__main__":
    app()
