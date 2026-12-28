"""One-command resumable industrial naming sweep with local snapshots, hard gates, and receipts."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from naming_engine.corpus import (
    build_industrial_corpus_with_provenance,
    prerank_corpus_for_brief,
)
from naming_engine.dictation import DictationResult, check_names, dictation_settings
from naming_engine.gates import (
    DEFAULT_DOMAIN_ALLOWLIST,
    DEFAULT_MAX_FREQUENCY_RANK,
    DEFAULT_MAX_LENGTH,
    DEFAULT_MIN_LENGTH,
    check_coined_edit_gate,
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
from naming_engine.meaning_fit import (
    MeaningFitScore,
    _expand_brief_tokens,
    build_brief_text,
    codex_batch_judge_callable,
    judge_meaning_batches,
    judge_meaning_comparative,
    score_meaning_embeddings,
    wordnet_meaning_text,
)
from naming_engine.models import CandidateSeed, Ranking
from naming_engine.pipeline import open_project
from naming_engine.ranking import BLOCKING_COLLISION_STATUSES, score_candidate_composite
from naming_engine.stage_cache import (
    default_stage_versions,
    make_checkpoint_row,
    recompute_stale_stages,
    record_verification_checkpoints,
)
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
    require_meaning_fit: bool = False,
    include_held: bool = False,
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

    allowed_statuses = (
        ("verified_clean", "verified_soft", "held_for_review")
        if include_held
        else ("verified_clean", "verified_soft")
    )
    for cand in cands:
        if cand.get("generator_name") == "manual":
            rejected_count += 1
            continue
        if cand["stage_status"] not in allowed_statuses:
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
        eval_rationale = str((eval_row or {}).get("rationale") or "").strip()
        eval_rubric = (eval_row or {}).get("rubric_scores") or {}
        meaning_passed = bool(eval_row and eval_rationale and eval_rubric.get("passed", True))
        if require_meaning_fit and not meaning_passed:
            rejected_count += 1
            continue

        meta = cand.get("generation_meta") or {}
        receipt = {
            "generator": cand.get("generator_name"),
            "stages": {
                "local_gates": {
                    "passed": True,
                    "checked_at": meta.get("local_gate_checked_at") or now_iso,
                    "details": local_eval.details,
                },
                "meaning_fit": {
                    "passed": meaning_passed if eval_row else None,
                    "score": eval_row["composite_score"] if eval_row else None,
                    "rationale": eval_rationale or None,
                    "model": eval_row.get("evaluator_model") if eval_row else None,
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
                "rationale": eval_rationale or None,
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
    include_coined: bool = False,
    hold_for_review: bool = False,
    surfaces: list[str] | None = None,
    run_dictation: bool = True,
    min_embedding_score: float = 25.0,
    meaning_judge: str = "none",
    min_judge_score: float = 65.0,
    judge_callable: Callable[[str], str] | None = None,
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
    recompute_stale_first: bool = True,
) -> dict[str, Any]:
    """Run a resumable industrial sweep with local snapshots, hard gates, and stage receipts."""
    if store.get_project(slug) is None:
        store.create_project(slug, profile_name, {})
    proj, profile = open_project(store, slug)
    brief = proj["brief_json"] or {}
    tone = (brief.get("frame") or {}).get("tone_profile", "organic_grounded")
    eff_max_syl = profile.max_syllables if max_syllables is None else max_syllables
    stage_versions = default_stage_versions(profile_dictation=profile.dictation)

    stale_recompute_report: dict[str, Any] | None = None
    if recompute_stale_first and words_override is None:
        stale_recompute_report = recompute_stale_stages(
            store,
            slug,
            limit=verify_batch_limit,
            meaning_judge=meaning_judge,
            min_embedding_score=min_embedding_score,
            min_judge_score=min_judge_score,
            judge_callable=judge_callable,
            verifiers_override=verifiers_override,
            dictation_fn=dictation_fn,
            transport=transport,
        )

    t_start = time.monotonic()
    index_sync_report: dict[str, Any] | None = None
    t0 = time.monotonic()
    if sync_indexes:
        index_sync_report = sync_local_indexes(cache_dir=cache_dir, transport=transport)
    t_index_sync = round(time.monotonic() - t0, 3)

    t0 = time.monotonic()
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

    corpus = build_industrial_corpus_with_provenance(
        words_override=words_override,
        cache_dir=cache_dir,
        include_coined=include_coined,
        store=store,
    )
    brief_text_for_rank = build_brief_text(brief)
    if words_override is None and brief_text_for_rank:
        corpus = prerank_corpus_for_brief(
            corpus,
            brief_tokens=_expand_brief_tokens(brief_text_for_rank),
        )
    corpus_size = len(corpus)

    prev_state = dict(brief.get("sweep_state") or {})
    cursor = 0 if reset_cursor else min(int(prev_state.get("cursor", 0)), corpus_size)
    start_cursor = cursor

    dropped_by_reason: dict[str, int] = {}
    scanned_this_run = 0
    local_survivors: list[tuple[CandidateSeed, float]] = []
    admitted_names: list[str] = []
    seen_roots: set[str] = set()
    rankings: dict[str, Ranking] = {}
    now_iso = datetime.now(UTC).isoformat()

    word_budget = corpus_size - cursor if max_words_per_run is None else max(0, max_words_per_run)
    end_limit = min(corpus_size, cursor + word_budget)

    while cursor < end_limit and len(local_survivors) < verify_batch_limit:
        chunk_end = min(end_limit, cursor + max(1, batch_size))
        for idx in range(cursor, chunk_end):
            entry = corpus[idx]
            word = str(entry["word"])
            meaning_hint = str(entry.get("meaning") or "")
            entry_source = str(
                entry.get("source") or ("coined" if meaning_hint else "industrial_sweep")
            )
            entry_roots = entry.get("roots_json") or {}
            is_coined = entry_source == "coined"
            root_list = [
                str(r).strip().lower() for r in (entry_roots.get("roots") or []) if str(r).strip()
            ]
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

            if is_coined:
                if root_list and any(r in seen_roots for r in root_list):
                    dropped_by_reason["coined_duplicate_root"] = (
                        dropped_by_reason.get("coined_duplicate_root", 0) + 1
                    )
                    continue
                coined_reasons = check_coined_edit_gate(
                    word,
                    is_coined=True,
                    roots=root_list,
                    existing_candidates=admitted_names,
                    frequency_ranks=freq_ranks,
                )
                if coined_reasons:
                    dropped_by_reason[coined_reasons[0]] = (
                        dropped_by_reason.get(coined_reasons[0], 0) + 1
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
            resolved_meaning = meaning_hint or wordnet_meaning_text(word)[:160]
            seed = CandidateSeed(
                name=word,
                generator_name=SWEEP_GENERATOR_NAME,
                generation_meta={
                    "source": entry_source,
                    "method": (
                        entry_roots.get("method")
                        or ("coined_sweep" if entry_source == "coined" else "industrial_sweep")
                    ),
                    "language": str(entry.get("language") or "en"),
                    "field": str(entry.get("field") or "general"),
                    "license": str(entry.get("license") or ""),
                    "sound_spelling": str(entry.get("sound_spelling") or ""),
                    "roots": entry_roots,
                    "meaning": resolved_meaning,
                    "syllables": gate.details.get("syllables"),
                    "local_gate_checked_at": now_iso,
                    "local_gate_details": gate.details,
                    "local_snapshots": snapshots.summary(),
                },
            )
            local_survivors.append((seed, q_score))
            admitted_names.append(word)
            if is_coined:
                seen_roots.update(root_list)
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
    if local_survivors:
        store.upsert_stage_checkpoints(
            [
                make_checkpoint_row(
                    seed.normalized_name,
                    "phonetic_quality",
                    project_id=proj["id"],
                    stage_version=stage_versions["phonetic_quality"],
                    status="passed",
                    payload={"quality_score": q_score, **seed.generation_meta},
                )
                for seed, q_score in local_survivors
            ]
        )
    t_local_stage = round(time.monotonic() - t0, 3)

    # Stage 1b & 1c: Meaning-fit embedding + optional batched judge BEFORE network/dictation.
    t0 = time.monotonic()
    brief_text = build_brief_text(brief)
    positive_exemplars = list(
        dict.fromkeys(
            [
                *[
                    str(x).strip().lower()
                    for x in (brief.get("positive_examples") or [])
                    if str(x).strip()
                ],
                *[
                    r["normalized_name"]
                    for r in store.list_reviews(proj["id"])
                    if r.get("verdict") in ("liked", "locked", "shortlisted")
                ],
            ]
        )
    )
    meaning_entered = len(local_survivors)
    embedding_survivors: list[MeaningFitScore] = []
    judged_results: list[MeaningFitScore] = []
    meaning_survivor_names: list[str] = [seed.normalized_name for seed, _ in local_survivors]

    effective_judge = judge_callable
    if effective_judge is None and meaning_judge in ("codex", "codex-compare"):
        effective_judge = codex_batch_judge_callable()

    if local_survivors and (brief_text or effective_judge is not None):
        cand_pairs = [
            (seed.normalized_name, str(seed.generation_meta.get("meaning") or ""))
            for seed, _ in local_survivors
        ]
        emb_scores = score_meaning_embeddings(
            cand_pairs,
            brief_text=brief_text or slug,
            positive_exemplars=positive_exemplars,
            min_embedding_score=min_embedding_score,
        )
        for item in emb_scores:
            if item.passed:
                embedding_survivors.append(item)
            else:
                dropped_by_reason["meaning_embedding_below_bar"] = (
                    dropped_by_reason.get("meaning_embedding_below_bar", 0) + 1
                )
                cand = store.get_candidate_by_name(proj["id"], item.name)
                if cand is not None:
                    store.update_candidate_status(cand["id"], "disqualified")

        if effective_judge is not None and embedding_survivors:
            if meaning_judge == "codex-compare":
                direct_rejects = [
                    r["normalized_name"]
                    for r in store.list_reviews(proj["id"])
                    if r.get("verdict") == "rejected"
                    and str(r.get("entered_by") or "user").lower() == "user"
                ][:12]
                judged_results = judge_meaning_comparative(
                    embedding_survivors,
                    brief_text=brief_text or slug,
                    liked_anchors=positive_exemplars,
                    rejected_anchors=direct_rejects,
                    min_judge_score=min_judge_score,
                    judge_callable=effective_judge,
                )
            else:
                judged_results = judge_meaning_batches(
                    embedding_survivors,
                    brief_text=brief_text or slug,
                    positive_exemplars=positive_exemplars,
                    min_judge_score=min_judge_score,
                    judge_callable=effective_judge,
                )
            meaning_survivor_names = []
            for item in judged_results:
                cand = store.get_candidate_by_name(proj["id"], item.name)
                if cand is not None:
                    store.record_evaluation(
                        cand["id"],
                        f"meaning_fit:{meaning_judge if meaning_judge != 'none' else 'custom'}",
                        item.combined_score,
                        {
                            "embedding_score": item.embedding_score,
                            "judge_score": item.judge_score,
                            "passed": item.passed,
                        },
                        item.rationale or "rejected_by_meaning_judge",
                    )
                if item.passed:
                    meaning_survivor_names.append(item.name)
                else:
                    dropped_by_reason["meaning_judge_below_bar"] = (
                        dropped_by_reason.get("meaning_judge_below_bar", 0) + 1
                    )
                    if cand is not None:
                        store.update_candidate_status(cand["id"], "disqualified")
        else:
            meaning_survivor_names = [item.name for item in embedding_survivors]
        meaning_ckpts = [
            make_checkpoint_row(
                item.name,
                "meaning_fit",
                project_id=proj["id"],
                stage_version=stage_versions["meaning_fit"],
                status="passed" if item.passed else "failed",
                payload=item.as_dict(),
            )
            for item in (judged_results if judged_results else emb_scores)
        ]
        store.upsert_stage_checkpoints(meaning_ckpts)
    t_meaning_stage = round(time.monotonic() - t0, 3)

    t0 = time.monotonic()
    verified_counts: dict[str, int] = {}
    network_survivor_names: list[str] = []
    if meaning_survivor_names:
        runner = AsyncVerificationRunner(
            store,
            profile,
            transport=transport,
            verifiers=verifiers_override,
        )
        ver_results = asyncio.run(
            runner.verify_names(meaning_survivor_names, surfaces_override=surfaces)
        )
        record_verification_checkpoints(store, ver_results, versions=stage_versions)
        for name in meaning_survivor_names:
            cand = store.get_candidate_by_name(proj["id"], name)
            if cand is None:
                continue
            status = classify_candidate_outcome(ver_results.get(name, {}))
            persisted_status = (
                "held_for_review"
                if (hold_for_review and status in ("verified_clean", "verified_soft"))
                else status
            )
            store.update_candidate_status(cand["id"], persisted_status)
            verified_counts[status] = verified_counts.get(status, 0) + 1
            if status in ("verified_clean", "verified_soft"):
                network_survivor_names.append(name)
    t_verify_stage = round(time.monotonic() - t0, 3)

    t0 = time.monotonic()
    dictation_counts: dict[str, int] = {}
    dictation_rejected: dict[str, list[str]] = {}
    if run_dictation and network_survivor_names:
        d_settings = dictation_settings(profile.dictation)
        runner_fn = dictation_fn if dictation_fn is not None else check_names
        dict_ckpts: list[dict[str, Any]] = []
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
            if d_res.status != "not_tested":
                dict_ckpts.append(
                    make_checkpoint_row(
                        d_res.name,
                        "dictation",
                        project_id=proj["id"],
                        stage_version=stage_versions["dictation"],
                        status="passed" if not gate_reasons else "failed",
                        payload={"dictation": d_res.as_dict(), "gate_reasons": gate_reasons},
                    )
                )
        store.upsert_stage_checkpoints(dict_ckpts)
    t_dictation_stage = round(time.monotonic() - t0, 3)

    t0 = time.monotonic()
    survivor_report = build_verified_survivors(
        store,
        slug,
        limit=target_survivors,
        require_dictation=run_dictation,
        require_meaning_fit=effective_judge is not None,
        include_held=hold_for_review,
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
    if survivor_report["survivors"]:
        store.upsert_stage_checkpoints(
            [
                make_checkpoint_row(
                    s["name"],
                    "ranking",
                    project_id=proj["id"],
                    stage_version=stage_versions["ranking"],
                    status="passed",
                    payload={
                        "composite_score": s["composite_score"],
                        "quality_score": s["quality_score"],
                        "dictation_score": s["dictation_score"],
                    },
                )
                for s in survivor_report["survivors"]
            ]
        )
    t_receipt_stage = round(time.monotonic() - t0, 3)
    t_total = round(time.monotonic() - t_start, 3)

    return {
        "project": slug,
        "profile": profile.name,
        "run_id": run_id,
        "stale_recomputed": stale_recompute_report,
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
        "stage_counts": {
            "local_gates": {"entered": scanned_this_run, "exited": len(local_survivors)},
            "meaning_fit": {
                "entered": meaning_entered,
                "embedding_exited": len(embedding_survivors)
                if (brief_text or effective_judge is not None)
                else meaning_entered,
                "exited": len(meaning_survivor_names),
            },
            "network_verify": {
                "entered": len(meaning_survivor_names),
                "exited": len(network_survivor_names),
            },
            "dictation": {
                "entered": len(network_survivor_names) if run_dictation else 0,
                "exited": (len(network_survivor_names) - len(dictation_rejected))
                if run_dictation
                else 0,
            },
            "verified_survivors": {"total_returned": len(survivor_report["survivors"])},
        },
        "timings_seconds": {
            "index_sync": t_index_sync,
            "local_gates": t_local_stage,
            "meaning_fit": t_meaning_stage,
            "network_verify": t_verify_stage,
            "dictation": t_dictation_stage,
            "receipts": t_receipt_stage,
            "total": t_total,
        },
        "dropped_by_reason": dropped_by_reason,
        "survivors": survivor_report["survivors"],
    }


def judge_existing_candidates(
    store: StorageAdapter,
    slug: str,
    *,
    statuses: Sequence[str] = ("verified_clean", "verified_soft"),
    apply_local_gates: bool = True,
    min_embedding_score: float = 20.0,
    meaning_judge: str = "codex",
    min_judge_score: float = 65.0,
    judge_callable: Callable[[str], str] | None = None,
    cache_dir: Path | None = None,
    owned_names_file: Path | None = None,
    extra_positive_examples: Sequence[str] = (),
    extra_brief_context: str = "",
) -> dict[str, Any]:
    """Run local gates + meaning-fit embedding + batched model judge over existing candidates."""
    t_start = time.monotonic()
    proj, profile = open_project(store, slug)
    brief = proj["brief_json"] or {}
    tone = (brief.get("frame") or {}).get("tone_profile", "organic_grounded")
    owned = load_owned_names(owned_names_file)
    freq_ranks = load_cached_frequency(cache_dir)
    reviewed = store.get_reviewed_names(proj["id"])
    reviews = store.list_reviews(proj["id"])

    raw_cands = store.list_candidates(proj["id"], stage_statuses=list(statuses))
    waiting = [c for c in raw_cands if c["normalized_name"] not in reviewed]

    dropped_local: dict[str, str] = {}
    after_local: list[dict[str, Any]] = []
    for cand in waiting:
        norm = cand["normalized_name"]
        if apply_local_gates:
            gate = evaluate_local_gates(
                norm,
                max_syllables=profile.max_syllables,
                owned_names=owned,
                frequency_ranks=freq_ranks,
                tone_profile=tone,
            )
            if not gate.passed:
                dropped_local[norm] = gate.reasons[0]
                store.update_candidate_status(cand["id"], "disqualified")
                continue
        after_local.append(cand)

    brief_text = " ".join(p for p in (build_brief_text(brief), extra_brief_context.strip()) if p)
    positive_exemplars = list(
        dict.fromkeys(
            [
                *[str(x).strip().lower() for x in extra_positive_examples if str(x).strip()],
                *[
                    str(x).strip().lower()
                    for x in (brief.get("positive_examples") or [])
                    if str(x).strip()
                ],
                *[
                    r["normalized_name"]
                    for r in reviews
                    if r.get("verdict") in ("liked", "locked", "shortlisted")
                ],
            ]
        )
    )

    cand_by_name = {c["normalized_name"]: c for c in after_local}
    pairs = [
        (
            c["normalized_name"],
            str((c.get("generation_meta") or {}).get("meaning") or "")
            or wordnet_meaning_text(c["normalized_name"])[:160],
        )
        for c in after_local
    ]
    emb_scores = score_meaning_embeddings(
        pairs,
        brief_text=brief_text or slug,
        positive_exemplars=positive_exemplars,
        min_embedding_score=min_embedding_score,
    )
    emb_passed: list[MeaningFitScore] = []
    dropped_embedding: list[str] = []
    for item in emb_scores:
        if item.passed:
            emb_passed.append(item)
        else:
            dropped_embedding.append(item.name)
            store.update_candidate_status(cand_by_name[item.name]["id"], "disqualified")

    effective_judge = judge_callable
    if effective_judge is None and meaning_judge == "codex":
        effective_judge = codex_batch_judge_callable()

    judged = (
        judge_meaning_batches(
            emb_passed,
            brief_text=brief_text or slug,
            positive_exemplars=positive_exemplars,
            min_judge_score=min_judge_score,
            judge_callable=effective_judge,
        )
        if effective_judge is not None
        else emb_passed
    )
    passed_items: list[dict[str, Any]] = []
    dropped_judge: list[dict[str, Any]] = []
    for item in judged:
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
            item.rationale or "rejected_by_meaning_judge",
        )
        if item.passed:
            passed_items.append(item.as_dict())
        else:
            dropped_judge.append(item.as_dict())
            store.update_candidate_status(cand["id"], "disqualified")

    passed_items.sort(key=lambda r: (-r["combined_score"], r["name"]))
    return {
        "project": slug,
        "entered": len(waiting),
        "after_local_gates": len(after_local),
        "after_embedding": len(emb_passed),
        "passed_count": len(passed_items),
        "dropped_local_count": len(dropped_local),
        "dropped_embedding_count": len(dropped_embedding),
        "dropped_judge_count": len(dropped_judge),
        "elapsed_seconds": round(time.monotonic() - t_start, 3),
        "passed": passed_items,
    }


def promote_held_candidates(
    store: StorageAdapter,
    slug: str,
    *,
    names: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Promote vetted held_for_review candidates to verified_clean / verified_soft."""
    proj, _profile = open_project(store, slug)
    held = store.list_candidates(proj["id"], stage_statuses=["held_for_review"])
    allow = {n.strip().lower() for n in names} if names is not None else None
    colls = store.get_collisions_by_names([c["normalized_name"] for c in held])
    promoted: list[str] = []
    for cand in held:
        norm = cand["normalized_name"]
        if allow is not None and norm not in allow:
            continue
        c_colls = colls.get(norm) or {}
        statuses = [str(v.get("status") or "") for v in c_colls.values()]
        target = "verified_soft" if "soft_collision" in statuses else "verified_clean"
        store.update_candidate_status(cand["id"], target)
        promoted.append(norm)
    return {"project": slug, "promoted_count": len(promoted), "promoted": promoted}
