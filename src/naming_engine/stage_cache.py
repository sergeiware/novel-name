"""Modular stage-versioned caching and selective stage invalidation."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx

from naming_engine.dictation import DictationResult, check_names, dictation_settings
from naming_engine.gates import check_dictation_gate, evaluate_local_gates, load_owned_names
from naming_engine.index_snapshots import load_cached_frequency
from naming_engine.meaning_fit import (
    build_brief_text,
    codex_batch_judge_callable,
    judge_meaning_batches,
    score_meaning_embeddings,
    wordnet_meaning_text,
)
from naming_engine.pipeline import open_project
from naming_engine.ranking import score_candidate_composite
from naming_engine.storage.adapter import NOT_TESTED, StorageAdapter
from naming_engine.verifiers import (
    AsyncVerificationRunner,
    VerifierAdapter,
    classify_candidate_outcome,
)

STAGE_NAMES: tuple[str, ...] = (
    "phonetic_quality",
    "meaning_fit",
    "registry_tier1",
    "registry_tier2",
    "web_brand",
    "dictation",
    "ranking",
)

GLOBAL_STAGES: frozenset[str] = frozenset(
    {"phonetic_quality", "registry_tier1", "registry_tier2", "web_brand"}
)
PROJECT_STAGES: frozenset[str] = frozenset({"meaning_fit", "dictation", "ranking"})

STAGE_SCHEMA_VERSIONS: dict[str, str] = {
    "phonetic_quality": "v1",
    "meaning_fit": "v1",
    "registry_tier1": "v1",
    "registry_tier2": "v1",
    "web_brand": "v1",
    "dictation": "v1",
    "ranking": "v1",
}

STAGE_TTL_DAYS: dict[str, int | None] = {
    "phonetic_quality": None,
    "meaning_fit": None,
    "registry_tier1": 14,
    "registry_tier2": 7,
    "web_brand": 7,
    "dictation": 30,
    "ranking": None,
}

_TIER1_SURFACES: frozenset[str] = frozenset({"pypi", "crates", "npm", "homebrew"})
_TIER2_SURFACES: frozenset[str] = frozenset({"github"})


def normalize_stage_name(stage: str) -> str:
    cleaned = stage.strip().lower().replace("-", "_")
    aliases = {
        "github": "registry_tier2",
        "tier1": "registry_tier1",
        "tier2": "registry_tier2",
        "registry": "registry_tier1",
        "quality": "phonetic_quality",
        "phonetic": "phonetic_quality",
        "meaning": "meaning_fit",
        "brand": "web_brand",
    }
    resolved = aliases.get(cleaned, cleaned)
    if resolved not in STAGE_NAMES:
        raise ValueError(
            f"Unknown stage {stage!r}. Valid stages: {', '.join(STAGE_NAMES)}"
        )
    return resolved


def stage_project_scope(stage_name: str, project_id: str) -> str:
    return "" if stage_name in GLOBAL_STAGES else project_id


def compute_stage_version(
    stage_name: str,
    config: dict[str, Any] | None = None,
    *,
    schema_override: str | None = None,
) -> str:
    """Return a deterministic stage version string combining schema version + config hash."""
    canonical = normalize_stage_name(stage_name)
    base = schema_override or STAGE_SCHEMA_VERSIONS[canonical]
    if not config:
        return base
    encoded = json.dumps(config, sort_keys=True, default=str).encode("utf-8")
    digest = hashlib.sha256(encoded).hexdigest()[:8]
    return f"{base}:{digest}"


def compute_stage_expires_at(stage_name: str, *, now: datetime | None = None) -> datetime | None:
    ttl_days = STAGE_TTL_DAYS.get(stage_name)
    if ttl_days is None:
        return None
    ts = now or datetime.now(UTC)
    return ts + timedelta(days=ttl_days)


def is_checkpoint_valid(
    row: dict[str, Any] | None,
    expected_version: str,
    *,
    now: datetime | None = None,
) -> bool:
    """True only when row exists, is not stale/error, matches version, and is unexpired."""
    if row is None:
        return False
    status = str(row.get("status") or "")
    if status in ("stale", "error"):
        return False
    if row.get("invalidated_at") is not None:
        return False
    if str(row.get("stage_version") or "") != expected_version:
        return False
    expires_at = row.get("expires_at")
    if expires_at is not None:
        ts = now or datetime.now(UTC)
        exp = expires_at if expires_at.tzinfo is not None else expires_at.replace(tzinfo=UTC)
        if exp <= ts:
            return False
    return True


def make_checkpoint_row(
    candidate_name: str,
    stage_name: str,
    *,
    project_id: str,
    stage_version: str,
    status: str,
    payload: dict[str, Any],
    now: datetime | None = None,
) -> dict[str, Any]:
    canonical = normalize_stage_name(stage_name)
    ts = now or datetime.now(UTC)
    return {
        "candidate_name": candidate_name.strip().lower(),
        "project_id": stage_project_scope(canonical, project_id),
        "stage_name": canonical,
        "stage_version": stage_version,
        "status": status,
        "payload_json": payload,
        "computed_at": ts,
        "expires_at": compute_stage_expires_at(canonical, now=ts),
        "invalidated_at": None,
        "invalidation_reason": "",
    }


def record_verification_checkpoints(
    store: StorageAdapter,
    ver_results: dict[str, dict[str, Any]],
    *,
    versions: dict[str, str],
    now: datetime | None = None,
) -> int:
    """Persist registry_tier1, registry_tier2, and web_brand checkpoints from verifier outputs."""
    ts = now or datetime.now(UTC)
    rows: list[dict[str, Any]] = []
    for name, surf_map in ver_results.items():
        tier1_data = {
            s: {"status": res.status, "evidence": res.evidence}
            for s, res in surf_map.items()
            if s in _TIER1_SURFACES
        }
        if tier1_data:
            t1_statuses = [v["status"] for v in tier1_data.values()]
            if any(st in ("taken", "active_collision", "blocked") for st in t1_statuses):
                t1_status = "failed"
            elif "error" in t1_statuses:
                t1_status = "error"
            else:
                t1_status = "passed"
            rows.append(
                make_checkpoint_row(
                    name,
                    "registry_tier1",
                    project_id="",
                    stage_version=versions["registry_tier1"],
                    status=t1_status,
                    payload={"surfaces": tier1_data},
                    now=ts,
                )
            )

        tier2_data = {
            s: {"status": res.status, "evidence": res.evidence}
            for s, res in surf_map.items()
            if s in _TIER2_SURFACES
        }
        if tier2_data:
            gh_st = tier2_data["github"]["status"]
            t2_status = (
                "failed"
                if gh_st in ("taken", "active_collision", "blocked")
                else ("error" if gh_st == "error" else "passed")
            )
            rows.append(
                make_checkpoint_row(
                    name,
                    "registry_tier2",
                    project_id="",
                    stage_version=versions["registry_tier2"],
                    status=t2_status,
                    payload={"surfaces": tier2_data},
                    now=ts,
                )
            )

        wb_res = surf_map.get("web_brand")
        if wb_res is not None:
            wb_status = (
                "failed"
                if wb_res.status in ("taken", "active_collision", "blocked")
                else ("error" if wb_res.status == "error" else "passed")
            )
            rows.append(
                make_checkpoint_row(
                    name,
                    "web_brand",
                    project_id="",
                    stage_version=versions["web_brand"],
                    status=wb_status,
                    payload={"status": wb_res.status, "evidence": wb_res.evidence},
                    now=ts,
                )
            )

    return store.upsert_stage_checkpoints(rows)


def invalidate_stage(
    store: StorageAdapter,
    stage: str,
    *,
    project_slug: str | None = None,
    names: Sequence[str] | None = None,
    reason: str = "",
) -> dict[str, Any]:
    """Selectively mark ONLY one stage stale, preserving all other valid stage checkpoints."""
    canonical = normalize_stage_name(stage)
    project_id: str | None = None
    if project_slug:
        proj = store.get_project(project_slug)
        if proj is None:
            raise ValueError(f"Unknown project: {project_slug}")
        project_id = "" if canonical in GLOBAL_STAGES else proj["id"]
    elif canonical in GLOBAL_STAGES:
        project_id = ""

    cleaned_names = [n.strip().lower() for n in names if n and n.strip()] if names else None
    count = store.invalidate_stage_checkpoints(
        canonical,
        project_id=project_id,
        candidate_names=cleaned_names,
        reason=reason.strip() or f"manual_invalidation:{canonical}",
    )
    return {
        "stage": canonical,
        "scope": "global" if canonical in GLOBAL_STAGES else "project",
        "project": project_slug,
        "names": cleaned_names,
        "reason": reason.strip() or f"manual_invalidation:{canonical}",
        "invalidated_count": count,
    }


def default_stage_versions(
    *,
    profile_dictation: dict[str, Any] | None = None,
    version_overrides: dict[str, str] | None = None,
) -> dict[str, str]:
    overrides = version_overrides or {}
    d_cfg = dictation_settings(profile_dictation or {}) if profile_dictation is not None else None
    return {
        "phonetic_quality": overrides.get(
            "phonetic_quality", compute_stage_version("phonetic_quality")
        ),
        "meaning_fit": overrides.get("meaning_fit", compute_stage_version("meaning_fit")),
        "registry_tier1": overrides.get(
            "registry_tier1", compute_stage_version("registry_tier1")
        ),
        "registry_tier2": overrides.get(
            "registry_tier2", compute_stage_version("registry_tier2")
        ),
        "web_brand": overrides.get("web_brand", compute_stage_version("web_brand")),
        "dictation": overrides.get("dictation", compute_stage_version("dictation", d_cfg)),
        "ranking": overrides.get("ranking", compute_stage_version("ranking")),
    }


def stages_status(
    store: StorageAdapter,
    *,
    project_slug: str | None = None,
    version_overrides: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Return per-stage valid/stale/version-mismatch/expired checkpoint counts."""
    project_id: str | None = None
    profile_dictation: dict[str, Any] | None = None
    if project_slug:
        proj, profile = open_project(store, project_slug)
        project_id = proj["id"]
        profile_dictation = profile.dictation
    versions = default_stage_versions(
        profile_dictation=profile_dictation,
        version_overrides=version_overrides,
    )
    summary = store.stage_checkpoints_summary(versions, project_id=project_id)
    return {
        "project": project_slug,
        "versions": versions,
        "stages": summary,
    }


def recompute_stale_stages(
    store: StorageAdapter,
    slug: str,
    *,
    stages: Sequence[str] | None = None,
    limit: int = 60,
    meaning_judge: str = "none",
    min_embedding_score: float = 25.0,
    min_judge_score: float = 65.0,
    judge_callable: Callable[[str], str] | None = None,
    verifiers_override: dict[str, VerifierAdapter] | None = None,
    dictation_fn: Callable[[list[str], dict[str, Any]], list[DictationResult]] | None = None,
    version_overrides: dict[str, str] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Recompute ONLY stale, expired, or version-mismatched stages; reuse all valid ones."""
    proj, profile = open_project(store, slug)
    brief = proj["brief_json"] or {}
    tone = (brief.get("frame") or {}).get("tone_profile", "organic_grounded")
    versions = default_stage_versions(
        profile_dictation=profile.dictation,
        version_overrides=version_overrides,
    )
    target_stages = (
        [normalize_stage_name(s) for s in stages] if stages else list(STAGE_NAMES)
    )

    cands = store.list_candidates(proj["id"])
    cand_by_name = {c["normalized_name"]: c for c in cands}
    names = list(cand_by_name.keys())
    if not names:
        return {
            "project": slug,
            "checked_candidates": 0,
            "reused_by_stage": {},
            "recomputed_by_stage": {},
        }

    now = datetime.now(UTC)
    existing = store.get_stage_checkpoints(names, stage_names=target_stages, project_id=proj["id"])

    reused_by_stage: dict[str, int] = {s: 0 for s in target_stages}
    recomputed_by_stage: dict[str, int] = {s: 0 for s in target_stages}
    stale_by_stage: dict[str, list[str]] = {s: [] for s in target_stages}

    for name in names:
        for stage in target_stages:
            row = existing.get((name, stage))
            if is_checkpoint_valid(row, versions[stage], now=now):
                reused_by_stage[stage] += 1
            elif row is not None:
                # Only recompute stages that already have a stale/expired/version-bumped checkpoint.
                stale_by_stage[stage].append(name)

    for stage in target_stages:
        stale_by_stage[stage] = stale_by_stage[stage][:limit]

    owned = load_owned_names()
    freq_ranks = load_cached_frequency()

    # 1. phonetic_quality
    if stale_by_stage.get("phonetic_quality"):
        rows: list[dict[str, Any]] = []
        for name in stale_by_stage["phonetic_quality"]:
            gate = evaluate_local_gates(
                name,
                max_syllables=profile.max_syllables,
                owned_names=owned,
                frequency_ranks=freq_ranks,
                tone_profile=tone,
            )
            rows.append(
                make_checkpoint_row(
                    name,
                    "phonetic_quality",
                    project_id=proj["id"],
                    stage_version=versions["phonetic_quality"],
                    status="passed" if gate.passed else "failed",
                    payload={"passed": gate.passed, "reasons": gate.reasons, **gate.details},
                    now=now,
                )
            )
        recomputed_by_stage["phonetic_quality"] = store.upsert_stage_checkpoints(rows)

    # 2. meaning_fit
    if stale_by_stage.get("meaning_fit"):
        brief_text = build_brief_text(brief) or slug
        pos_ex = [
            str(x).strip().lower()
            for x in (brief.get("positive_examples") or [])
            if str(x).strip()
        ]
        pairs = [
            (
                name,
                str((cand_by_name[name].get("generation_meta") or {}).get("meaning") or "")
                or wordnet_meaning_text(name)[:160],
            )
            for name in stale_by_stage["meaning_fit"]
        ]
        emb_scores = score_meaning_embeddings(
            pairs,
            brief_text=brief_text,
            positive_exemplars=pos_ex,
            min_embedding_score=min_embedding_score,
        )
        eff_judge = judge_callable
        if eff_judge is None and meaning_judge == "codex":
            eff_judge = codex_batch_judge_callable()
        final_scores = (
            judge_meaning_batches(
                emb_scores,
                brief_text=brief_text,
                positive_exemplars=pos_ex,
                min_judge_score=min_judge_score,
                judge_callable=eff_judge,
            )
            if eff_judge is not None and emb_scores
            else emb_scores
        )
        rows = []
        for item in final_scores:
            cand = cand_by_name[item.name]
            store.record_evaluation(
                cand["id"],
                f"meaning_fit:{meaning_judge}",
                item.combined_score,
                {
                    "embedding_score": item.embedding_score,
                    "judge_score": item.judge_score,
                    "passed": item.passed,
                },
                item.rationale or "recomputed_meaning_fit",
            )
            rows.append(
                make_checkpoint_row(
                    item.name,
                    "meaning_fit",
                    project_id=proj["id"],
                    stage_version=versions["meaning_fit"],
                    status="passed" if item.passed else "failed",
                    payload=item.as_dict(),
                    now=now,
                )
            )
        recomputed_by_stage["meaning_fit"] = store.upsert_stage_checkpoints(rows)

    # 3. registry_tier1 / registry_tier2 / web_brand (only the specific stale stage surfaces!)
    surface_groups: list[tuple[str, list[str]]] = [
        ("registry_tier1", [s for s in profile.profile_surfaces() if s in _TIER1_SURFACES]),
        ("registry_tier2", ["github"]),
        ("web_brand", ["web_brand"]),
    ]
    for stage, stage_surfaces in surface_groups:
        to_run = stale_by_stage.get(stage) or []
        if not to_run or not stage_surfaces:
            continue
        runner = AsyncVerificationRunner(
            store,
            profile,
            transport=transport,
            verifiers=verifiers_override,
        )
        ver_results = asyncio.run(
            runner.verify_names(to_run, surfaces_override=stage_surfaces, skip_cache=True)
        )
        record_verification_checkpoints(store, ver_results, versions=versions, now=now)
        for name in to_run:
            cand = cand_by_name[name]
            status = classify_candidate_outcome(ver_results.get(name, {}))
            if status == "eliminated_taken":
                store.update_candidate_status(cand["id"], status)
        recomputed_by_stage[stage] = len(to_run)

    # 4. dictation
    if stale_by_stage.get("dictation"):
        d_settings = dictation_settings(profile.dictation)
        runner_fn = dictation_fn if dictation_fn is not None else check_names
        rows = []
        for d_res in runner_fn(stale_by_stage["dictation"], d_settings):
            cand = cand_by_name.get(d_res.name)
            if cand is not None and d_res.status != "not_tested":
                store.record_dictation(cand["id"], d_res)
            gate_reasons = check_dictation_gate(d_res.as_dict())
            status = "passed" if not gate_reasons else "failed"
            if cand is not None and gate_reasons:
                store.update_candidate_status(cand["id"], "disqualified")
            rows.append(
                make_checkpoint_row(
                    d_res.name,
                    "dictation",
                    project_id=proj["id"],
                    stage_version=versions["dictation"],
                    status=status,
                    payload={"dictation": d_res.as_dict(), "gate_reasons": gate_reasons},
                    now=now,
                )
            )
        recomputed_by_stage["dictation"] = store.upsert_stage_checkpoints(rows)

    # 5. ranking
    if stale_by_stage.get("ranking"):
        colls = store.get_collisions_by_names(stale_by_stage["ranking"])
        dictated = store.get_dictation_by_candidates(
            {cand_by_name[n]["id"] for n in stale_by_stage["ranking"]}
        )
        reviews = store.list_reviews(proj["id"])
        rules = store.get_taste_rules(proj["id"])
        rows = []
        for name in stale_by_stage["ranking"]:
            cand = cand_by_name[name]
            bd = score_candidate_composite(
                name,
                collisions=colls.get(name) or {},
                required_surfaces=profile.required_surfaces,
                dictation_info=dictated.get(cand["id"], dict(NOT_TESTED)),
                reviews=reviews,
                taste_rules=rules,
                suite_anchors=owned,
                tone_profile=tone,
                max_syllables=profile.max_syllables,
            )
            rank_ok = bd.registry_gate_passed and bd.quality_passed
            rows.append(
                make_checkpoint_row(
                    name,
                    "ranking",
                    project_id=proj["id"],
                    stage_version=versions["ranking"],
                    status="passed" if rank_ok else "failed",
                    payload=bd.as_dict(),
                    now=now,
                )
            )
        recomputed_by_stage["ranking"] = store.upsert_stage_checkpoints(rows)

    return {
        "project": slug,
        "checked_candidates": len(names),
        "versions": versions,
        "reused_by_stage": reused_by_stage,
        "recomputed_by_stage": recomputed_by_stage,
    }
