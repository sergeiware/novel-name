"""The generate, verify, dictation, rank, re-evaluate and judge stages."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

from naming_engine.dictation import (
    DictationResult,
    check_names,
    dictation_settings,
)
from naming_engine.generators import run_generators
from naming_engine.judge import JudgeBackend, judge_project_candidates
from naming_engine.models import CandidateSeed, Ranking
from naming_engine.prefilter import prefilter_candidates
from naming_engine.profiles import DomainProfile, load_profile
from naming_engine.ranking import score_candidate_composite
from naming_engine.storage.adapter import NOT_TESTED, StorageAdapter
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
    excluded_history = store.get_reviewed_names(
        proj["id"], verdicts=("batch_skipped", "locked")
    ) | store.get_reviewed_names(proj["id"], verdicts=("rejected",), all_projects=True)
    outcome = prefilter_candidates(
        raw,
        profile,
        excluded_history=excluded_history,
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


def _round_robin_by_generator(
    candidates: list[dict[str, Any]], limit: int
) -> list[dict[str, Any]]:
    """Round-robin candidates by generator so no single one starves verify."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for cand in candidates:
        key = str(cand.get("generator_name") or "unknown")
        buckets.setdefault(key, []).append(cand)
    out: list[dict[str, Any]] = []
    keys = list(buckets.keys())
    idx = 0
    while len(out) < limit and keys:
        next_keys: list[str] = []
        for k in keys:
            bucket = buckets[k]
            if idx < len(bucket):
                out.append(bucket[idx])
                if len(out) >= limit:
                    break
                if idx + 1 < len(bucket):
                    next_keys.append(k)
        keys = next_keys
        idx += 1
    return out


def verify(
    store: StorageAdapter,
    slug: str,
    *,
    limit: int = 100,
    surfaces: list[str] | None = None,
    skip_cache: bool = False,
) -> dict[str, Any]:
    proj, profile = open_project(store, slug)
    all_pending = store.list_candidates(
        proj["id"], stage_statuses=["filtered", "verification_incomplete"], limit=None
    )
    pending = _round_robin_by_generator(all_pending, limit)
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


def rank_project(
    store: StorageAdapter,
    slug: str,
    *,
    limit: int = 50,
    include_disqualified: bool = False,
    require_dictation: bool = False,
) -> dict[str, Any]:
    """Score and rank project candidates with transparent 0-100 composite breakdown."""
    proj, profile = open_project(store, slug)
    brief = proj["brief_json"] or {}
    tone = (brief.get("frame") or {}).get("tone_profile", "organic_grounded")
    rules = store.get_taste_rules(proj["id"])
    reviews = store.list_reviews(proj["id"])
    global_rejected = store.get_reviewed_names(
        proj["id"], verdicts=("rejected",), all_projects=True
    )
    anchors = [
        r.pattern_or_text.lower()
        for r in rules
        if r.rule_type == "anchor" and r.polarity == "prefer"
    ]
    cands = store.list_candidates(proj["id"])
    collisions = store.get_collisions_by_names([c["normalized_name"] for c in cands])
    dictated = store.get_dictation_by_candidates({c["id"] for c in cands})
    evaluations = store.get_latest_evaluations([c["id"] for c in cands])

    ranked: list[dict[str, Any]] = []
    excluded_count = 0
    for cand in cands:
        norm = cand["normalized_name"]
        if not include_disqualified and (
            cand["stage_status"] in ("disqualified", "reviewed:rejected") or norm in global_rejected
        ):
            excluded_count += 1
            continue
        dict_info = dictated.get(cand["id"], dict(NOT_TESTED))
        if (
            not include_disqualified
            and require_dictation
            and dict_info.get("status") == "not_tested"
        ):
            excluded_count += 1
            continue
        eval_row = evaluations.get(cand["id"])
        if not include_disqualified and eval_row is not None:
            rubric = eval_row.get("rubric_scores") or {}
            if rubric.get("passed") is False:
                excluded_count += 1
                continue
        breakdown = score_candidate_composite(
            norm,
            collisions=collisions.get(norm),
            required_surfaces=profile.required_surfaces,
            dictation_info=dict_info,
            reviews=reviews,
            taste_rules=rules,
            suite_anchors=anchors,
            tone_profile=tone,
            max_syllables=profile.max_syllables,
        )
        if not include_disqualified and (
            not breakdown.registry_gate_passed
            or not breakdown.quality_passed
            or bool(breakdown.disqualify_reasons)
        ):
            excluded_count += 1
            continue
        ranked.append(
            {
                "stage_status": cand["stage_status"],
                "collisions": collisions.get(norm, {}),
                "judge_score": eval_row["composite_score"] if eval_row else None,
                "rationale": eval_row["rationale"] if eval_row else "",
                **breakdown.as_dict(),
            }
        )

    ranked.sort(key=lambda row: (-row["composite_score"], row["name"]))
    return {
        "project": slug,
        "profile": profile.name,
        "required_surfaces": profile.required_surfaces,
        "max_syllables": profile.max_syllables,
        "excluded_disqualified": excluded_count,
        "candidates": ranked[:limit],
    }


def reevaluate_project(
    store: StorageAdapter,
    slug: str,
    *,
    include_reviewed: bool = False,
) -> dict[str, Any]:
    """Re-run latest hard registry gate, quality gate, and composite scoring over all candidates."""
    proj, profile = open_project(store, slug)
    brief = proj["brief_json"] or {}
    tone = (brief.get("frame") or {}).get("tone_profile", "organic_grounded")
    rules = store.get_taste_rules(proj["id"])
    reviews = store.list_reviews(proj["id"])
    anchors = [
        r.pattern_or_text.lower()
        for r in rules
        if r.rule_type == "anchor" and r.polarity == "prefer"
    ]
    cands = store.list_candidates(proj["id"])
    collisions = store.get_collisions_by_names([c["normalized_name"] for c in cands])
    dictated = store.get_dictation_by_candidates({c["id"] for c in cands})

    updated_rankings: dict[str, Ranking] = {}
    disqualified_names: list[str] = []
    retained = 0
    status_changes = 0

    for cand in cands:
        norm = cand["normalized_name"]
        current_status = cand["stage_status"]
        if not include_reviewed and current_status.startswith("reviewed:"):
            retained += 1
            continue

        breakdown = score_candidate_composite(
            norm,
            collisions=collisions.get(norm),
            required_surfaces=profile.required_surfaces,
            dictation_info=dictated.get(cand["id"], dict(NOT_TESTED)),
            reviews=reviews,
            taste_rules=rules,
            suite_anchors=anchors,
            tone_profile=tone,
            max_syllables=profile.max_syllables,
        )

        failed_hard = (
            not breakdown.registry_gate_passed
            or not breakdown.quality_passed
            or "dictation_common_word_collision" in breakdown.disqualify_reasons
            or "previously_rejected" in breakdown.disqualify_reasons
        )
        if failed_hard:
            new_status = "disqualified"
            disqualified_names.append(norm)
        else:
            retained += 1
            if current_status == "disqualified":
                cand_colls = collisions.get(norm) or {}
                if cand_colls:
                    statuses = [info.get("status") for info in cand_colls.values()]
                    new_status = (
                        "verified_soft"
                        if any(s in ("soft_collision", "squatted_or_inactive") for s in statuses)
                        else "verified_clean"
                    )
                else:
                    new_status = "filtered"
            else:
                new_status = current_status

        if new_status != current_status:
            store.update_candidate_status(cand["id"], new_status)
            status_changes += 1

        updated_rankings[norm] = Ranking(
            score=round(breakdown.composite_score / 100.0, 4),
            relevance=cand["relevance"],
            length_fit=cand["length_fit"] if cand["length_fit"] is not None else 1.0,
        )

    store.update_candidate_rankings(proj["id"], updated_rankings)
    return {
        "project": slug,
        "profile": profile.name,
        "evaluated": len(cands),
        "disqualified": len(disqualified_names),
        "retained": retained,
        "status_changes": status_changes,
        "disqualified_names": sorted(disqualified_names),
    }


def judge(
    store: StorageAdapter,
    slug: str,
    *,
    names: Sequence[str] | None = None,
    limit: int = 25,
    backend: str | JudgeBackend = "heuristic",
    model_id: str | None = None,
    persist: bool = True,
) -> dict[str, Any]:
    """Run the outcome-driven judge on project candidates."""
    _, profile = open_project(store, slug)
    return judge_project_candidates(
        store,
        slug,
        profile=profile,
        names=names,
        limit=limit,
        backend=backend,
        model_id=model_id,
        persist=persist,
    )


def run_pipeline(
    store: StorageAdapter,
    slug: str,
    *,
    generate_limit: int = 300,
    verify_limit: int = 100,
    dictation_limit: int = 20,
    judge_limit: int = 25,
    top: int = 20,
    generators: list[str] | None = None,
    frame: dict[str, Any] | None = None,
    surfaces: list[str] | None = None,
    run_dictation: bool = True,
    judge_backend: str | JudgeBackend = "heuristic",
    judge_model: str | None = None,
) -> dict[str, Any]:
    """Run generate -> verify -> re-evaluate -> dictation -> judge -> rank in one call."""
    stages: dict[str, Any] = {}
    if generate_limit > 0:
        stages["generate"] = generate(
            store, slug, limit=generate_limit, generators=generators, frame=frame
        )
    if verify_limit > 0:
        stages["verify"] = verify(store, slug, limit=verify_limit, surfaces=surfaces)
    stages["re_evaluate"] = reevaluate_project(store, slug)
    if run_dictation and dictation_limit > 0:
        stages["dictation"] = dictation(store, slug, limit=dictation_limit)
        stages["re_evaluate_post_dictation"] = reevaluate_project(store, slug)
    if judge_limit > 0:
        stages["judge"] = judge(
            store,
            slug,
            limit=judge_limit,
            backend=judge_backend,
            model_id=judge_model,
            persist=True,
        )
    ranked = rank_project(store, slug, limit=top, require_dictation=run_dictation)
    return {
        "project": slug,
        "profile": ranked["profile"],
        "required_surfaces": ranked["required_surfaces"],
        "stages": stages,
        "candidates": ranked["candidates"],
    }
