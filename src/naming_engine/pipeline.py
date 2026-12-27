"""The generate, verify and dictation stages, shared by the CLI and the MCP server."""

from __future__ import annotations

import asyncio
from typing import Any

from naming_engine.dictation import (
    DictationResult,
    check_names,
    dictation_settings,
)
from naming_engine.generators import run_generators
from naming_engine.models import CandidateSeed
from naming_engine.prefilter import prefilter_candidates
from naming_engine.profiles import DomainProfile, load_profile
from naming_engine.storage.adapter import StorageAdapter
from naming_engine.verifiers import AsyncVerificationRunner, classify_candidate_outcome


class UnknownProjectError(ValueError):
    pass


def open_project(store: StorageAdapter, slug: str) -> tuple[dict[str, Any], DomainProfile]:
    proj = store.get_project(slug)
    if not proj:
        raise UnknownProjectError(f"Unknown project: {slug}")
    brief = proj["brief_json"] or {}
    return proj, load_profile(proj["domain_profile"], overrides=brief.get("profile_overrides"))


def generate(
    store: StorageAdapter,
    slug: str,
    *,
    limit: int = 500,
    generators: list[str] | None = None,
    frame: dict[str, Any] | None = None,
) -> dict[str, Any]:
    proj, profile = open_project(store, slug)
    brief = proj["brief_json"] or {}
    if frame is not None:
        # The frame is saved before generation. A failed run can use it on retry.
        brief = store.merge_project_brief(slug, {"frame": frame})
        if brief is None:
            raise UnknownProjectError(f"Unknown project: {slug}")
    names = generators or list(profile.generators)
    raw = run_generators(names, brief, profile, limit=limit)
    rules = store.get_taste_rules(proj["id"])
    outcome = prefilter_candidates(
        raw,
        profile,
        excluded_history=store.get_reviewed_names(
            proj["id"], verdicts=("rejected", "batch_skipped", "locked")
        ),
        taste_rules=rules,
        suite_anchors={
            r.pattern_or_text.lower()
            for r in rules
            if r.rule_type == "anchor" and r.polarity == "prefer"
        },
        brief=brief,
    )
    run_id = store.create_generation_run(
        proj["id"], names, {"limit": limit}, len(raw), len(outcome.kept)
    )
    inserted = store.upsert_candidates(
        proj["id"],
        outcome.kept,
        run_id=run_id,
        stage_status="filtered",
        rankings=outcome.rankings,
    )
    return {
        "project": slug,
        "run_id": run_id,
        "raw": len(raw),
        "filtered": len(outcome.kept),
        "inserted": inserted,
        "dropped": outcome.dropped,
    }


def verify(
    store: StorageAdapter,
    slug: str,
    *,
    limit: int = 100,
    surfaces: list[str] | None = None,
    skip_cache: bool = False,
) -> dict[str, Any]:
    proj, profile = open_project(store, slug)
    pending = store.list_candidates(
        proj["id"], stage_statuses=["filtered", "verification_incomplete"], limit=limit
    )
    runner = AsyncVerificationRunner(store, profile)
    results = asyncio.run(
        runner.verify_names(
            [c["normalized_name"] for c in pending],
            surfaces_override=surfaces,
            skip_cache=skip_cache,
        )
    )
    counts: dict[str, int] = {}
    for cand in pending:
        status = classify_candidate_outcome(results.get(cand["normalized_name"], {}))
        store.update_candidate_status(cand["id"], status)
        counts[status] = counts.get(status, 0) + 1
    return {"project": slug, "checked": len(pending), "outcomes": counts}


def dictation(
    store: StorageAdapter,
    slug: str,
    *,
    names: list[str] | None = None,
    limit: int = 10,
    recheck: bool = False,
) -> dict[str, Any]:
    """Check the given names, or the best survivors that have no result yet."""
    proj, profile = open_project(store, slug)
    if names:
        chosen = list(dict.fromkeys(n.strip().lower() for n in names if n.strip()))
    else:
        rows = store.get_survivors(proj["id"], limit=None)
        waiting = [r for r in rows if recheck or r["dictation"]["status"] == "not_tested"]
        chosen = [r["normalized_name"] for r in waiting[:limit]]

    settings = dictation_settings(profile.dictation)
    results: list[DictationResult] = []
    for result in check_names(chosen, settings):
        results.append(result)
        if result.status == "not_tested":
            continue
        store.upsert_candidates(
            proj["id"], [(CandidateSeed(result.name, "manual"), None)], stage_status="filtered"
        )
        candidate = store.get_candidate_by_name(proj["id"], result.name)
        assert candidate is not None
        store.record_dictation(candidate["id"], result)
    counts: dict[str, int] = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    return {
        "project": slug,
        "outcomes": counts,
        "results": [r.as_dict() for r in results],
    }
