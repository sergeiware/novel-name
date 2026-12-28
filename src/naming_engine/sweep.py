"""One-command resumable industrial naming sweep with local snapshots, hard gates, and receipts."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from naming_engine.corpus import build_industrial_corpus
from naming_engine.dictation import DictationResult, check_names, dictation_settings
from naming_engine.gates import (
    DEFAULT_DOMAIN_ALLOWLIST,
    DEFAULT_MAX_FREQUENCY_RANK,
    DEFAULT_MAX_LENGTH,
    DEFAULT_MIN_LENGTH,
    check_dictation_gate,
    evaluate_local_gates,
    load_owned_names,
)
from naming_engine.index_snapshots import (
    LocalRegistrySnapshots,
    load_cached_frequency,
    refresh_crates_snapshot,
    refresh_frequency_snapshot,
    refresh_homebrew_snapshot,
    refresh_pypi_snapshot,
)
from naming_engine.models import CandidateSeed, Ranking
from naming_engine.pipeline import open_project
from naming_engine.ranking import BLOCKING_COLLISION_STATUSES, score_candidate_composite
from naming_engine.storage.adapter import NOT_TESTED, StorageAdapter
from naming_engine.verifiers import (
    DEFAULT_USER_AGENT,
    AsyncVerificationRunner,
    VerifierAdapter,
    classify_candidate_outcome,
)

SWEEP_GENERATOR_NAME = "industrial_sweep"


async def sync_local_indexes_async(
    *,
    cache_dir: Path | None = None,
    force: bool = False,
    include_crates: bool = True,
    include_frequency: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Refresh daily local registry snapshots (PyPI /simple/, Homebrew, crates.io, frequency)."""
    async with httpx.AsyncClient(
        timeout=httpx.Timeout(60.0, connect=10.0),
        headers={"User-Agent": DEFAULT_USER_AGENT},
        transport=transport,
        follow_redirects=True,
    ) as client:
        pypi = await refresh_pypi_snapshot(client, cache_dir=cache_dir, force=force)
        hb = await refresh_homebrew_snapshot(client, cache_dir=cache_dir, force=force)
        freq = (
            await refresh_frequency_snapshot(client, cache_dir=cache_dir, force=force)
            if include_frequency
            else load_cached_frequency(cache_dir)
        )
    crates = refresh_crates_snapshot(cache_dir=cache_dir, force=force) if include_crates else None
    return {
        "pypi_count": len(pypi) if pypi is not None else None,
        "crates_count": len(crates) if crates is not None else None,
        "homebrew_formulae_count": len(hb[0]) if hb is not None else None,
        "homebrew_casks_count": len(hb[1]) if hb is not None else None,
        "frequency_count": len(freq) if freq is not None else None,
    }


def sync_local_indexes(
    *,
    cache_dir: Path | None = None,
    force: bool = False,
    include_crates: bool = True,
    include_frequency: bool = True,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    return asyncio.run(
        sync_local_indexes_async(
            cache_dir=cache_dir,
            force=force,
            include_crates=include_crates,
            include_frequency=include_frequency,
            transport=transport,
        )
    )


def _iso_utc(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def _profile_surfaces_expected(
    profile_verification: dict[str, Any],
    required_surfaces: Sequence[str],
    surfaces_override: Sequence[str] | None,
) -> list[str]:
    if surfaces_override:
        return list(dict.fromkeys(surfaces_override))
    ordered: list[str] = []
    for tier in profile_verification.get("tiers") or []:
        for surf in tier.get("surfaces") or []:
            if surf not in ordered:
                ordered.append(surf)
    for surf in required_surfaces:
        if surf not in ordered:
            ordered.append(surf)
    return ordered or ["pypi", "crates", "github"]


def build_verified_survivors(
    store: StorageAdapter,
    slug: str,
    *,
    limit: int = 50,
    require_dictation: bool = True,
    surfaces_override: Sequence[str] | None = None,
    min_length: int = DEFAULT_MIN_LENGTH,
    max_length: int = DEFAULT_MAX_LENGTH,
    max_syllables: int | None = None,
    owned_names: Sequence[str] | None = None,
    cache_dir: Path | None = None,
    frequency_ranks: dict[str, int] | None = None,
    max_frequency_rank: int = DEFAULT_MAX_FREQUENCY_RANK,
    domain_allowlist: frozenset[str] = DEFAULT_DOMAIN_ALLOWLIST,
) -> dict[str, Any]:
    """Return ONLY pipeline candidates that passed every stage, each with its stage receipt.

    Manually added names (generator_name == 'manual') are never admitted to the survivor list.
    """
    proj, profile = open_project(store, slug)
    brief = proj["brief_json"] or {}
    tone = (brief.get("frame") or {}).get("tone_profile", "organic_grounded")
    eff_max_syl = profile.max_syllables if max_syllables is None else max_syllables
    owned = tuple(owned_names) if owned_names is not None else load_owned_names()
    eff_freq = frequency_ranks if frequency_ranks is not None else load_cached_frequency(cache_dir)

    rejected = store.get_reviewed_names(proj["id"], verdicts=("rejected",), all_projects=True)
    skipped = store.get_reviewed_names(proj["id"], verdicts=("batch_skipped", "locked"))
    rules = store.get_taste_rules(proj["id"])
    reviews = store.list_reviews(proj["id"])
    expected_surfaces = _profile_surfaces_expected(
        profile.verification, profile.required_surfaces, surfaces_override
    )

    cands = store.list_candidates(proj["id"])
    collisions = store.get_collisions_by_names([c["normalized_name"] for c in cands])
    dictated = store.get_dictation_by_candidates({c["id"] for c in cands})
    evaluations = store.get_latest_evaluations([c["id"] for c in cands])

    survivors: list[dict[str, Any]] = []
    rejected_count = 0
    now_iso = datetime.now(UTC).isoformat()

    for cand in cands:
        if cand.get("generator_name") == "manual":
            rejected_count += 1
            continue
        if cand["stage_status"] not in ("verified_clean", "verified_soft"):
            rejected_count += 1
            continue
        norm = cand["normalized_name"]
        local_eval = evaluate_local_gates(
            norm,
            min_length=min_length,
            max_length=max_length,
            max_syllables=eff_max_syl,
            owned_names=owned,
            rejected_names=rejected,
            skipped_names=skipped,
            frequency_ranks=eff_freq,
            max_frequency_rank=max_frequency_rank,
            domain_allowlist=domain_allowlist,
            tone_profile=tone,
        )
        if not local_eval.passed:
            rejected_count += 1
            continue

        cand_colls = collisions.get(norm) or {}
        verification_receipt: dict[str, Any] = {}
        verification_ok = True
        for surf in expected_surfaces:
            info = cand_colls.get(surf)
            if info is None:
                verification_ok = False
                break
            status = str(info.get("status") or "")
            if status in BLOCKING_COLLISION_STATUSES or status == "error":
                verification_ok = False
                break
            verification_receipt[surf] = {
                "status": status,
                "checked_at": _iso_utc(info.get("checked_at")),
                "evidence": info.get("evidence") or {},
            }
        if not verification_ok:
            rejected_count += 1
            continue

        dict_info = dictated.get(cand["id"], dict(NOT_TESTED))
        if require_dictation:
            dict_reasons = check_dictation_gate(dict_info)
            if dict_reasons:
                rejected_count += 1
                continue

        breakdown = score_candidate_composite(
            norm,
            collisions=cand_colls,
            required_surfaces=profile.required_surfaces,
            dictation_info=dict_info,
            reviews=reviews,
            taste_rules=rules,
            suite_anchors=owned,
            tone_profile=tone,
            max_syllables=eff_max_syl,
        )
        if not breakdown.registry_gate_passed or not breakdown.quality_passed:
            rejected_count += 1
            continue

        eval_row = evaluations.get(cand["id"])
        meta = cand.get("generation_meta") or {}
        receipt = {
            "generator": cand.get("generator_name"),
            "stages": {
                "local_gates": {
                    "passed": True,
                    "checked_at": meta.get("local_gate_checked_at") or now_iso,
                    "details": local_eval.details,
                },
                "verification": verification_receipt,
                "dictation": {
                    "status": dict_info.get("status", "not_tested"),
                    "heard": dict_info.get("heard"),
                    "total": dict_info.get("total"),
                    "checked_at": _iso_utc(dict_info.get("checked_at")),
                },
            },
        }
        survivors.append(
            {
                "name": norm,
                "stage_status": cand["stage_status"],
                "composite_score": breakdown.composite_score,
                "quality_score": breakdown.quality_score,
                "dictation_score": breakdown.dictation_score,
                "feedback_alignment_score": breakdown.feedback_alignment_score,
                "judge_score": eval_row["composite_score"] if eval_row else None,
                "receipt": receipt,
            }
        )

    survivors.sort(key=lambda row: (-row["composite_score"], row["name"]))
    return {
        "project": slug,
        "profile": profile.name,
        "expected_surfaces": expected_surfaces,
        "require_dictation": require_dictation,
        "excluded_count": rejected_count,
        "survivors": survivors[:limit],
    }


def run_industrial_sweep(
    store: StorageAdapter,
    slug: str,
    *,
    profile_name: str = "oss-creative",
    words_override: Sequence[str] | None = None,
    cache_dir: Path | None = None,
    sync_indexes: bool = True,
    batch_size: int = 500,
    verify_batch_limit: int = 60,
    target_survivors: int = 20,
    max_words_per_run: int | None = None,
    reset_cursor: bool = False,
    surfaces: list[str] | None = None,
    run_dictation: bool = True,
    min_length: int = DEFAULT_MIN_LENGTH,
    max_length: int = DEFAULT_MAX_LENGTH,
    max_syllables: int | None = None,
    owned_names_file: Path | None = None,
    owned_names_override: Sequence[str] | None = None,
    frequency_ranks_override: dict[str, int] | None = None,
    max_frequency_rank: int = DEFAULT_MAX_FREQUENCY_RANK,
    domain_allowlist: frozenset[str] = DEFAULT_DOMAIN_ALLOWLIST,
    verifiers_override: dict[str, VerifierAdapter] | None = None,
    dictation_fn: Callable[[list[str], dict[str, Any]], list[DictationResult]] | None = None,
    transport: httpx.AsyncBaseTransport | None = None,
) -> dict[str, Any]:
    """Run a resumable industrial sweep with local snapshots, hard gates, and stage receipts."""
    if store.get_project(slug) is None:
        store.create_project(slug, profile_name, {})
    proj, profile = open_project(store, slug)
    brief = proj["brief_json"] or {}
    tone = (brief.get("frame") or {}).get("tone_profile", "organic_grounded")
    eff_max_syl = profile.max_syllables if max_syllables is None else max_syllables

    index_sync_report: dict[str, Any] | None = None
    if sync_indexes:
        index_sync_report = sync_local_indexes(cache_dir=cache_dir, transport=transport)

    snapshots = LocalRegistrySnapshots.load(cache_dir)
    freq_ranks = (
        frequency_ranks_override
        if frequency_ranks_override is not None
        else load_cached_frequency(cache_dir)
    )
    owned = (
        tuple(owned_names_override)
        if owned_names_override is not None
        else load_owned_names(owned_names_file)
    )

    rejected = store.get_reviewed_names(proj["id"], verdicts=("rejected",), all_projects=True)
    skipped = store.get_reviewed_names(proj["id"], verdicts=("batch_skipped", "locked"))
    already_in_project = {c["normalized_name"] for c in store.list_candidates(proj["id"])}

    corpus = build_industrial_corpus(words_override=words_override, cache_dir=cache_dir)
    corpus_size = len(corpus)

    prev_state = dict(brief.get("sweep_state") or {})
    cursor = 0 if reset_cursor else min(int(prev_state.get("cursor", 0)), corpus_size)
    start_cursor = cursor

    dropped_by_reason: dict[str, int] = {}
    scanned_this_run = 0
    local_survivors: list[tuple[CandidateSeed, float]] = []
    rankings: dict[str, Ranking] = {}
    now_iso = datetime.now(UTC).isoformat()

    word_budget = corpus_size - cursor if max_words_per_run is None else max(0, max_words_per_run)
    end_limit = min(corpus_size, cursor + word_budget)

    while cursor < end_limit and len(local_survivors) < verify_batch_limit:
        chunk_end = min(end_limit, cursor + max(1, batch_size))
        for idx in range(cursor, chunk_end):
            word = corpus[idx]
            scanned_this_run += 1
            if word in already_in_project:
                dropped_by_reason["already_checked"] = (
                    dropped_by_reason.get("already_checked", 0) + 1
                )
                continue
            if word in rejected:
                dropped_by_reason["previously_rejected"] = (
                    dropped_by_reason.get("previously_rejected", 0) + 1
                )
                continue
            if word in skipped:
                dropped_by_reason["previously_skipped"] = (
                    dropped_by_reason.get("previously_skipped", 0) + 1
                )
                continue

            local_taken = snapshots.taken_surfaces(word)
            blocking_local = [s for s in local_taken if s != "homebrew"]
            if blocking_local:
                key = f"local_snapshot_taken:{blocking_local[0]}"
                dropped_by_reason[key] = dropped_by_reason.get(key, 0) + 1
                continue

            gate = evaluate_local_gates(
                word,
                min_length=min_length,
                max_length=max_length,
                max_syllables=eff_max_syl,
                owned_names=owned,
                rejected_names=rejected,
                skipped_names=skipped,
                frequency_ranks=freq_ranks,
                max_frequency_rank=max_frequency_rank,
                domain_allowlist=domain_allowlist,
                tone_profile=tone,
            )
            if not gate.passed:
                reason = gate.reasons[0]
                dropped_by_reason[reason] = dropped_by_reason.get(reason, 0) + 1
                continue

            q_score = float(gate.details.get("quality_score", 0.0))
            seed = CandidateSeed(
                name=word,
                generator_name=SWEEP_GENERATOR_NAME,
                generation_meta={
                    "source": "industrial_sweep",
                    "method": "industrial_sweep",
                    "syllables": gate.details.get("syllables"),
                    "local_gate_checked_at": now_iso,
                    "local_gate_details": gate.details,
                    "local_snapshots": snapshots.summary(),
                },
            )
            local_survivors.append((seed, q_score))
            rankings[word] = Ranking(score=round(q_score, 4), relevance=None, length_fit=1.0)
            already_in_project.add(word)
            if len(local_survivors) >= verify_batch_limit:
                chunk_end = idx + 1
                break

        cursor = chunk_end
        store.merge_project_brief(
            slug,
            {
                "sweep_state": {
                    "cursor": cursor,
                    "corpus_size": corpus_size,
                    "completed": cursor >= corpus_size,
                    "updated_at": datetime.now(UTC).isoformat(),
                }
            },
        )

    run_id = store.create_generation_run(
        proj["id"],
        [SWEEP_GENERATOR_NAME],
        {
            "start_cursor": start_cursor,
            "end_cursor": cursor,
            "corpus_size": corpus_size,
            "max_length": max_length,
            "max_syllables": eff_max_syl,
        },
        scanned_this_run,
        len(local_survivors),
    )
    inserted = store.upsert_candidates(
        proj["id"],
        local_survivors,
        run_id=run_id,
        stage_status="filtered",
        rankings=rankings,
    )

    verified_counts: dict[str, int] = {}
    network_survivor_names: list[str] = []
    if local_survivors:
        runner = AsyncVerificationRunner(
            store,
            profile,
            transport=transport,
            verifiers=verifiers_override,
        )
        names_to_verify = [seed.normalized_name for seed, _ in local_survivors]
        ver_results = asyncio.run(runner.verify_names(names_to_verify, surfaces_override=surfaces))
        for name in names_to_verify:
            cand = store.get_candidate_by_name(proj["id"], name)
            if cand is None:
                continue
            status = classify_candidate_outcome(ver_results.get(name, {}))
            store.update_candidate_status(cand["id"], status)
            verified_counts[status] = verified_counts.get(status, 0) + 1
            if status in ("verified_clean", "verified_soft"):
                network_survivor_names.append(name)

    dictation_counts: dict[str, int] = {}
    dictation_rejected: dict[str, list[str]] = {}
    if run_dictation and network_survivor_names:
        d_settings = dictation_settings(profile.dictation)
        runner_fn = dictation_fn if dictation_fn is not None else check_names
        for d_res in runner_fn(network_survivor_names, d_settings):
            dictation_counts[d_res.status] = dictation_counts.get(d_res.status, 0) + 1
            cand = store.get_candidate_by_name(proj["id"], d_res.name)
            if cand is None:
                continue
            if d_res.status != "not_tested":
                store.record_dictation(cand["id"], d_res)
            gate_reasons = check_dictation_gate(d_res.as_dict())
            if gate_reasons:
                store.update_candidate_status(cand["id"], "disqualified")
                dictation_rejected[d_res.name] = gate_reasons
                for r in gate_reasons:
                    dropped_by_reason[r] = dropped_by_reason.get(r, 0) + 1

    survivor_report = build_verified_survivors(
        store,
        slug,
        limit=target_survivors,
        require_dictation=run_dictation,
        surfaces_override=surfaces,
        min_length=min_length,
        max_length=max_length,
        max_syllables=eff_max_syl,
        owned_names=owned,
        cache_dir=cache_dir,
        frequency_ranks=freq_ranks,
        max_frequency_rank=max_frequency_rank,
        domain_allowlist=domain_allowlist,
    )

    return {
        "project": slug,
        "profile": profile.name,
        "run_id": run_id,
        "index_sync": index_sync_report,
        "snapshots": snapshots.summary(),
        "cursor": {
            "start": start_cursor,
            "end": cursor,
            "corpus_size": corpus_size,
            "completed": cursor >= corpus_size,
        },
        "scanned": scanned_this_run,
        "local_survivors": len(local_survivors),
        "inserted": inserted,
        "verification": verified_counts,
        "dictation": {
            "outcomes": dictation_counts,
            "rejected": dictation_rejected,
        },
        "dropped_by_reason": dropped_by_reason,
        "survivors": survivor_report["survivors"],
    }
