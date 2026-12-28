"""Fast, configurable ad-hoc validation for single words or batches."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx

from naming_engine.dictation import check_names as run_dictation_check
from naming_engine.dictation import dictation_settings
from naming_engine.models import CollisionResult
from naming_engine.profiles import load_profile
from naming_engine.quality import assess_quality, quality_lexicon
from naming_engine.ranking import BLOCKING_COLLISION_STATUSES, evaluate_registry_gate
from naming_engine.verifiers import DEFAULT_USER_AGENT, VerifierAdapter, get_verifier


def _normalize_name(raw: str) -> str:
    return re.sub(r"[^a-z0-9-]", "", raw.strip().lower())


def _resolve_surfaces(
    profile_required: list[str],
    profile_surfaces: list[str],
    requested: list[str] | None,
) -> list[str]:
    if requested:
        cleaned = [s.strip().lower() for s in requested if s and s.strip()]
        return list(dict.fromkeys(cleaned))
    ordered: list[str] = []
    for surf in [*profile_required, "github", *profile_surfaces]:
        if surf not in ordered and surf in {
            "pypi",
            "crates",
            "npm",
            "github",
            "homebrew",
            "web_brand",
        }:
            ordered.append(surf)
    return ordered or ["pypi", "crates", "github"]


def _extract_top_github(collision: CollisionResult | None) -> dict[str, Any] | None:
    if collision is None:
        return None
    evidence = collision.evidence or {}
    hits = evidence.get("exact_hits") or []
    if not hits:
        return {
            "grade": evidence.get("grade", "clear"),
            "full_name": None,
            "stars": 0,
            "pushed_at": "",
            "description": "",
        }
    top = max(hits, key=lambda h: int(h.get("stars") or 0))
    return {
        "grade": evidence.get("grade", ""),
        "full_name": top.get("full_name", ""),
        "stars": int(top.get("stars") or 0),
        "pushed_at": str(top.get("pushed_at") or ""),
        "description": str(top.get("description") or ""),
    }


def _extract_top_web_brand(collision: CollisionResult | None) -> dict[str, Any] | None:
    if collision is None:
        return None
    evidence = collision.evidence or {}
    top = evidence.get("top_hit")
    checked_sources = list(evidence.get("checked_sources") or [])
    checked_at = str(evidence.get("checked_at") or "")
    if not isinstance(top, dict):
        return {
            "grade": str(evidence.get("grade") or "clear"),
            "source": None,
            "title": None,
            "url": None,
            "detail": "",
            "checked_sources": checked_sources,
            "checked_at": checked_at,
        }
    return {
        "grade": str(evidence.get("grade") or ""),
        "source": top.get("source"),
        "title": top.get("title"),
        "url": top.get("url"),
        "detail": str(top.get("detail") or ""),
        "checked_sources": checked_sources,
        "checked_at": checked_at,
    }


async def _run_verifiers_async(
    names: list[str],
    surfaces: list[str],
    profile_verifiers: dict[str, dict[str, Any]],
    verifier_overrides: dict[str, VerifierAdapter] | None = None,
) -> dict[str, dict[str, CollisionResult]]:
    overrides = verifier_overrides or {}
    adapters: dict[str, VerifierAdapter] = {
        surf: overrides[surf] if surf in overrides else get_verifier(surf) for surf in surfaces
    }
    by_name: dict[str, dict[str, CollisionResult]] = {n: {} for n in names}

    async with httpx.AsyncClient(
        headers={"User-Agent": DEFAULT_USER_AGENT},
        timeout=httpx.Timeout(12.0, connect=6.0),
        follow_redirects=True,
    ) as client:

        async def _check_surface(surf: str) -> tuple[str, list[CollisionResult]]:
            cfg = profile_verifiers.get(surf, {})
            results = await adapters[surf].check_batch(names, client, cfg)
            return surf, results

        gathered = await asyncio.gather(*(_check_surface(s) for s in surfaces))
        for surf, results in gathered:
            for res in results:
                if res.normalized_name in by_name:
                    by_name[res.normalized_name][surf] = res
    return by_name


def check_names_adhoc(
    names: list[str],
    *,
    profile: str = "oss-creative",
    surfaces: list[str] | None = None,
    include_dictation: bool = False,
    suite_anchors: list[str] | None = None,
    verifier_overrides: dict[str, VerifierAdapter] | None = None,
) -> dict[str, Any]:
    """Validate one or more candidate names immediately without creating a DB project."""
    cleaned_pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for raw in names:
        norm = _normalize_name(raw)
        if not norm or norm in seen:
            continue
        seen.add(norm)
        cleaned_pairs.append((raw.strip(), norm))
    if not cleaned_pairs:
        raise ValueError("Provide at least one non-empty candidate name.")

    prof = load_profile(profile)
    target_surfaces = _resolve_surfaces(
        list(prof.required_surfaces),
        prof.profile_surfaces(),
        surfaces,
    )
    normalized_list = [norm for _, norm in cleaned_pairs]
    surface_cfg = prof.verification.get("surface_config") or {}
    collisions_by_name = asyncio.run(
        _run_verifiers_async(
            normalized_list,
            target_surfaces,
            surface_cfg,
            verifier_overrides=verifier_overrides,
        )
    )

    dictation_by_name: dict[str, dict[str, Any]] = {}
    if include_dictation:
        d_results = run_dictation_check(normalized_list, dictation_settings(prof.dictation))
        for dr in d_results:
            dictation_by_name[dr.name] = {
                "status": dr.status,
                "heard": dr.heard,
                "total": dr.total,
                "misheard": (dr.misheard or [])[:3],
            }

    lex = quality_lexicon()
    required_checked = [s for s in prof.required_surfaces if s in target_surfaces]
    rows: list[dict[str, Any]] = []
    for raw, norm in cleaned_pairs:
        surf_map = collisions_by_name.get(norm, {})
        status_map = {surf: res.status for surf, res in surf_map.items()}
        gate = evaluate_registry_gate(surf_map, required_surfaces=required_checked)
        disqualify_reasons = list(gate.disqualify_reasons)
        web_brand_res = surf_map.get("web_brand")
        if web_brand_res is not None and web_brand_res.status in BLOCKING_COLLISION_STATUSES:
            disqualify_reasons.append("brand_collision:web_brand")
        gate_passed = gate.passed and not any(
            r.startswith("brand_collision:") for r in disqualify_reasons
        )
        q_report = assess_quality(
            norm,
            suite_anchors=suite_anchors or (),
            max_syllables=prof.max_syllables,
            lexicon=lex,
        )
        row: dict[str, Any] = {
            "name": raw,
            "normalized_name": norm,
            "registry_gate_passed": gate_passed,
            "disqualify_reasons": disqualify_reasons,
            "quality_passed": q_report.pass_gate,
            "quality_score": round(q_report.overall, 3),
            "quality_flags": list(q_report.flags),
            "surfaces": status_map,
            "top_github": _extract_top_github(surf_map.get("github")),
            "top_web_brand": _extract_top_web_brand(web_brand_res),
        }
        if include_dictation:
            row["dictation"] = dictation_by_name.get(norm)
        rows.append(row)

    return {
        "profile": prof.name,
        "max_syllables": prof.max_syllables,
        "required_surfaces": required_checked,
        "surfaces_checked": target_surfaces,
        "results": rows,
    }
