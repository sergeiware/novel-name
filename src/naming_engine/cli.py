"""Typer CLI for name-gen (alias: ng / naming)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import typer
import yaml

from naming_engine.generators import list_generators, run_generators
from naming_engine.mcp_server import run_stdio_server
from naming_engine.models import REVIEW_VERDICTS
from naming_engine.prefilter import prefilter_candidates
from naming_engine.profiles import (
    available_profiles,
    load_profile,
    load_riff_operations,
    ranking_lens,
)
from naming_engine.review_doc import (
    import_review_markdown,
    import_transcript_text,
    render_review_markdown,
)
from naming_engine.storage.adapter import StorageAdapter
from naming_engine.verifiers import (
    AsyncVerificationRunner,
    classify_candidate_outcome,
    list_verifiers,
)

app = typer.Typer(
    name="novel-name",
    help="Programmatic and agentic naming engine (aliases: nn, ng).",
    no_args_is_help=True,
)


def _storage(db: str | None, schema: str | None = None) -> StorageAdapter:
    resolved_schema = schema if schema is not None else os.environ.get("NAMING_ENGINE_DB_SCHEMA")
    adapter = StorageAdapter(db_url=db, schema=resolved_schema or None)
    adapter.init_db()
    return adapter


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
    row = store.create_project(project, loaded.name, brief)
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
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Run Stage 1 programmatic generators and Stage 2 deterministic pre-filtering."""
    store = _storage(db)
    proj = store.get_project(project)
    if not proj:
        typer.echo(f"Unknown project: {project}", err=True)
        raise typer.Exit(code=1)
    brief = dict(proj["brief_json"] or {})
    profile = load_profile(proj["domain_profile"], overrides=brief.get("profile_overrides"))
    gen_list = (
        [g.strip() for g in generators.split(",") if g.strip()]
        if generators
        else list(profile.generators)
    )

    raw_seeds = run_generators(gen_list, brief, profile, limit=limit)
    rules = store.get_taste_rules(proj["id"])
    excluded_history = store.get_reviewed_names(
        proj["id"], verdicts=("rejected", "batch_skipped", "locked")
    )
    suite_anchors = {
        r.pattern_or_text.lower()
        for r in rules
        if r.rule_type == "anchor" and r.polarity == "prefer"
    }
    outcome = prefilter_candidates(
        raw_seeds,
        profile,
        excluded_history=excluded_history,
        taste_rules=rules,
        suite_anchors=suite_anchors,
        brief_overrides=brief.get("prefilter_overrides"),
    )
    run_id = store.create_generation_run(
        proj["id"], gen_list, {"limit": limit}, len(raw_seeds), len(outcome.kept)
    )
    inserted = store.upsert_candidates(
        proj["id"], outcome.kept, run_id=run_id, stage_status="filtered"
    )
    typer.echo(
        json.dumps(
            {
                "project": project,
                "run_id": run_id,
                "raw": len(raw_seeds),
                "filtered": len(outcome.kept),
                "inserted": inserted,
                "dropped": outcome.dropped,
            },
            indent=2,
        )
    )


@app.command("verify")
def cmd_verify(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    limit: int = typer.Option(100, "--limit", "-n", help="Max filtered candidates to verify."),
    surfaces: str = typer.Option("", "--surfaces", help="Comma-separated surface override."),
    skip_cache: bool = typer.Option(False, "--skip-cache", help="Bypass TTL collision cache."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Run Stage 3 async collision verification with global TTL caching."""
    store = _storage(db)
    proj = store.get_project(project)
    if not proj:
        typer.echo(f"Unknown project: {project}", err=True)
        raise typer.Exit(code=1)
    brief = dict(proj["brief_json"] or {})
    profile = load_profile(proj["domain_profile"], overrides=brief.get("profile_overrides"))
    pending = store.list_candidates(
        proj["id"], stage_statuses=["filtered", "verification_incomplete"], limit=limit
    )
    names = [c["normalized_name"] for c in pending]
    surface_list = [s.strip() for s in surfaces.split(",") if s.strip()] or None

    runner = AsyncVerificationRunner(store, profile)
    results = asyncio.run(
        runner.verify_names(names, surfaces_override=surface_list, skip_cache=skip_cache)
    )
    counts: dict[str, int] = {}
    for cand in pending:
        norm = cand["normalized_name"]
        status = classify_candidate_outcome(results.get(norm, {}))
        store.update_candidate_status(cand["id"], status)
        counts[status] = counts.get(status, 0) + 1
    typer.echo(
        json.dumps(
            {"project": project, "checked": len(pending), "outcomes": counts},
            indent=2,
        )
    )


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
                "phonetic_score": r["phonetic_score"],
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
    typer.echo(f"{'NAME':<14} {'STATUS':<15} {'SCORE':>6} {'GEN':<22} SURFACES")
    for r in rows:
        surfaces = ", ".join(
            f"{s}={info['status']}" for s, info in sorted((r.get("collisions") or {}).items())
        )
        score = f"{r['phonetic_score']:.2f}" if r.get("phonetic_score") is not None else "  -"
        typer.echo(
            f"{r['name']:<14} {r['stage_status']:<15} {score:>6} "
            f"{r['generator_name']:<22} {surfaces}"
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


@app.command("export")
def cmd_export(
    project: str = typer.Option(..., "--project", "-p", help="Project slug."),
    limit: int = typer.Option(50, "--limit", "-n", help="Max survivors to include."),
    fmt: str = typer.Option("json", "--format", help="json or review-md."),
    output: Path | None = typer.Option(None, "--output", "-o", help="Write output to path."),
    db: str | None = typer.Option(None, "--db", help="Database URL."),
) -> None:
    """Export verified survivors and calibrated taste context for agentic scoring."""
    store = _storage(db)
    proj = store.get_project(project)
    if not proj:
        typer.echo(f"Unknown project: {project}", err=True)
        raise typer.Exit(code=1)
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
                "phonetic_score": s["phonetic_score"],
                "generator_name": s["generator_name"],
                "generation_meta": s["generation_meta"],
                "collisions": s["collisions"],
            }
            for s in survivors
        ],
    }
    if fmt == "review-md":
        text = render_review_markdown(proj, survivors, rules, reviews)
    else:
        text = json.dumps(payload, indent=2, default=str)
    if output is not None:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
        typer.echo(f"Exported {len(survivors)} survivors to {output}")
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
