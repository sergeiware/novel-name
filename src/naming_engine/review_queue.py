"""Continuous ranked review queue, live re-ranking on every answer, and background sweep loop."""

from __future__ import annotations

import logging
import threading
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import Any

from sqlalchemy import func, select

from naming_engine import pipeline
from naming_engine.online_learner import (
    NEGATIVE_VERDICTS,
    POSITIVE_VERDICTS,
    REASON_TAG_CHOICES,
    VALID_REASON_TAGS,
    OnlineTasteModel,
)
from naming_engine.profiles import load_profile
from naming_engine.quality import assess_quality, estimate_syllables
from naming_engine.ranking import BLOCKING_COLLISION_STATUSES, score_candidate_composite
from naming_engine.storage.adapter import StorageAdapter
from naming_engine.storage.schema import candidates, generation_runs

LOGGER = logging.getLogger(__name__)

ACTION_TO_VERDICT: dict[str, str] = {
    "yes": "liked",
    "like": "liked",
    "liked": "liked",
    "maybe": "shortlisted",
    "shortlisted": "shortlisted",
    "no": "rejected",
    "reject": "rejected",
    "rejected": "rejected",
    "lock": "locked",
    "locked": "locked",
}

QUEUE_READY_STATUSES: tuple[str, ...] = ("verified_clean", "verified_soft")


def _as_utc(value: Any) -> datetime | None:
    if not isinstance(value, datetime):
        return None
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _extract_meaning_and_origin(
    meta: dict[str, Any],
    rationale: str,
) -> tuple[str, str, str]:
    meaning = str(meta.get("meaning") or meta.get("definition") or meta.get("gloss") or "").strip()
    reasoning = str(meta.get("reasoning") or "").strip()
    origin = str(meta.get("origin") or meta.get("etymology") or meta.get("language") or "").strip()
    source_root = str(meta.get("source_root") or meta.get("root") or "").strip()
    method = str(meta.get("method") or "").strip().replace("_", " ")
    source = str(meta.get("source") or "").strip()
    domain = str(meta.get("domain") or meta.get("category") or meta.get("frame") or "").strip()

    if not origin:
        if source_root and method:
            origin = f'{method} from "{source_root}"'
        elif source_root:
            origin = f'from "{source_root}"'
        elif source:
            origin = source

    if not meaning and reasoning:
        concise = reasoning.split(" to evoke the role described as", 1)[0].strip()
        if concise and not concise.endswith("."):
            concise += "."
        meaning = concise[:180]
    if not meaning and origin and domain:
        meaning = f"{origin.capitalize()} ({domain} domain)."
    elif not meaning and origin:
        meaning = f"Derived {origin}."
    elif not meaning and rationale and "outcome rubric" not in rationale.lower():
        meaning = rationale.strip().splitlines()[0].strip()[:180]
    return meaning, origin, domain


def _has_blocking_collision(
    collisions: dict[str, Any],
    required_surfaces: list[str],
) -> bool:
    for surface in required_surfaces:
        if surface == "homebrew":
            continue
        info = collisions.get(surface)
        if not info:
            continue
        status = info.get("status") if isinstance(info, dict) else getattr(info, "status", None)
        if status in BLOCKING_COLLISION_STATUSES:
            return True
    return False


def _compute_stats(
    store: StorageAdapter,
    project: dict[str, Any],
    *,
    waiting_count: int,
    reviews: list[dict[str, Any]],
    model_diag: dict[str, Any],
) -> dict[str, Any]:
    project_id = project["id"]
    counts = store.project_counts(project_id)
    checked_count = sum(
        count for status, count in counts.items() if status not in ("generated", "filtered")
    )
    now = datetime.now(UTC)
    window_start = now - timedelta(hours=24)
    with store.engine.connect() as conn:
        recent_survivors = (
            conn.execute(
                select(func.count())
                .select_from(candidates)
                .where(
                    candidates.c.project_id == project_id,
                    candidates.c.stage_status.in_(
                        (
                            "verified_clean",
                            "verified_soft",
                            "reviewed:liked",
                            "reviewed:shortlisted",
                            "reviewed:rejected",
                            "reviewed:locked",
                        )
                    ),
                    candidates.c.created_at >= window_start,
                )
            ).scalar()
            or 0
        )
        earliest_recent = conn.execute(
            select(func.min(candidates.c.created_at)).where(
                candidates.c.project_id == project_id,
                candidates.c.created_at >= window_start,
            )
        ).scalar()
        runs_24h = (
            conn.execute(
                select(func.count())
                .select_from(generation_runs)
                .where(
                    generation_runs.c.project_id == project_id,
                    generation_runs.c.created_at >= window_start,
                )
            ).scalar()
            or 0
        )

    elapsed_hours = 1.0
    earliest_dt = _as_utc(earliest_recent)
    if earliest_dt is not None:
        elapsed_hours = max(0.25, (now - earliest_dt).total_seconds() / 3600.0)
    survivors_per_hour = round(recent_survivors / elapsed_hours) if recent_survivors else 0

    direct_reviews = [
        r for r in reviews if str(r.get("entered_by") or "user").strip().lower() == "user"
    ]
    bulk_review_count = len(reviews) - len(direct_reviews)

    liked_count = sum(
        1
        for r in direct_reviews
        if str(r.get("verdict") or "").lower() in ("liked", "like", "locked")
    )
    maybe_count = sum(
        1
        for r in direct_reviews
        if str(r.get("verdict") or "").lower() in ("shortlisted", "shortlist", "maybe")
    )
    rejected_count = sum(
        1 for r in direct_reviews if str(r.get("verdict") or "").lower() in NEGATIVE_VERDICTS
    )
    total_reviewed = len(direct_reviews)
    positive_total = sum(
        1 for r in direct_reviews if str(r.get("verdict") or "").lower() in POSITIVE_VERDICTS
    )
    liked_share = round((positive_total / total_reviewed) * 100.0, 1) if total_reviewed else 0.0

    recent_20 = direct_reviews[:20]
    recent_pos = sum(
        1 for r in recent_20 if str(r.get("verdict") or "").lower() in POSITIVE_VERDICTS
    )
    recent_liked_share = round((recent_pos / len(recent_20)) * 100.0, 1) if recent_20 else 0.0

    return {
        "checked_count": checked_count,
        "waiting_count": waiting_count,
        "survivors_per_hour": survivors_per_hour,
        "runs_24h": int(runs_24h),
        "reviewed_count": total_reviewed,
        "bulk_review_count": bulk_review_count,
        "liked_count": liked_count,
        "maybe_count": maybe_count,
        "rejected_count": rejected_count,
        "liked_share": liked_share,
        "recent_liked_share": recent_liked_share,
        "model": model_diag,
    }


@lru_cache(maxsize=8192)
def _cached_base_quality_score(norm: str) -> float:
    return round(assess_quality(norm).overall * 100.0, 2)


_MODEL_CACHE_LOCK = threading.Lock()
_MODEL_CACHE: dict[tuple[str, int, str], OnlineTasteModel] = {}


def build_online_model(
    store: StorageAdapter,
    project: dict[str, Any],
    reviews: list[dict[str, Any]],
) -> OnlineTasteModel:
    project_id = project["id"]
    latest_id = str(reviews[0].get("id") or "") if reviews else ""
    cache_key = (project_id, len(reviews), latest_id)
    with _MODEL_CACHE_LOCK:
        cached = _MODEL_CACHE.get(cache_key)
    if cached is not None:
        return cached
    all_cands = store.list_candidates(project_id)
    meta_by_norm = {
        c["normalized_name"]: {
            "generator_name": c.get("generator_name") or "",
            "phonetic_score": c.get("phonetic_score"),
            "generation_meta": c.get("generation_meta") or {},
        }
        for c in all_cands
    }
    model = OnlineTasteModel(reviews, candidate_meta=meta_by_norm)
    base_scores: dict[str, float] = {}
    for rev in reviews:
        norm = str(rev.get("normalized_name") or rev.get("name") or "").strip().lower()
        if not norm or norm in base_scores:
            continue
        base_scores[norm] = _cached_base_quality_score(norm)
    model.validate_against_history(base_scores)
    with _MODEL_CACHE_LOCK:
        if len(_MODEL_CACHE) > 32:
            _MODEL_CACHE.clear()
        _MODEL_CACHE[cache_key] = model
    return model


def _has_meaning_evaluation(eval_info: dict[str, Any] | None) -> bool:
    """Require a non-heuristic meaning evaluation with a plain fit-reason line."""
    if not eval_info:
        return False
    model_id = str(eval_info.get("model_id") or "").strip().lower()
    if not model_id or model_id.startswith(("heuristic", "stub", "dummy", "baseline")):
        return False
    rationale = str(eval_info.get("rationale") or "").strip()
    if not rationale:
        return False
    rubric = eval_info.get("rubric_scores")
    if isinstance(rubric, dict):
        if rubric.get("passed") is False or rubric.get("rejected") is True:
            return False
        verdict = str(rubric.get("verdict") or "").strip().lower()
        if verdict in {"reject", "rejected", "fail", "failed", "drop"}:
            return False
    comp = eval_info.get("composite_score")
    return isinstance(comp, (int, float)) and float(comp) > 0.0


def get_ranked_queue(
    store: StorageAdapter,
    project_slug: str,
    *,
    limit: int = 100,
    include_soft: bool = True,
    include_filtered: bool = False,
    prev_ranks: dict[str, int] | None = None,
) -> dict[str, Any]:
    """Return the live-ranked queue of unreviewed survivors and status metrics."""
    project = store.get_project(project_slug)
    if project is None:
        raise ValueError(f"Unknown project: {project_slug!r}")

    project_id = project["id"]
    profile = load_profile(project["domain_profile"])
    required_surfaces = profile.profile_surfaces() or ["pypi", "npm", "crates", "github"]
    max_syllables = int(profile.max_syllables)
    tone_profile = str(profile.scoring.get("tone_profile", "organic_grounded"))

    reviewed_names = store.get_reviewed_names(project_id)
    all_reviews = store.list_all_reviews()
    taste_rules = store.get_taste_rules(project_id)
    model = build_online_model(store, project, all_reviews)

    statuses = list(QUEUE_READY_STATUSES if include_soft else ("verified_clean",))
    if include_filtered:
        statuses.append("filtered")
    raw_candidates = store.list_candidates(project_id, stage_statuses=statuses)
    waiting = [c for c in raw_candidates if c["normalized_name"] not in reviewed_names]

    norms = [c["normalized_name"] for c in waiting]
    cand_ids = [c["id"] for c in waiting]
    collisions_map = store.get_collisions_by_names(norms)
    dictation_map = store.get_dictation_by_candidates(set(cand_ids))
    evals_map = store.get_latest_evaluations(cand_ids)

    scored_items: list[dict[str, Any]] = []
    for c in waiting:
        norm = c["normalized_name"]
        colls = collisions_map.get(norm, {})
        if c["stage_status"] != "filtered" and _has_blocking_collision(colls, required_surfaces):
            continue
        dict_info = dictation_map.get(c["id"])
        if (
            dict_info
            and dict_info.get("status") == "failed"
            and not dict_info.get("replacement_safe")
        ):
            continue
        eval_info = evals_map.get(c["id"]) or {}
        if not _has_meaning_evaluation(eval_info):
            continue
        rationale = str(eval_info.get("rationale") or "").strip()
        meta = c.get("generation_meta") or {}
        meaning, origin, domain = _extract_meaning_and_origin(meta, rationale)

        breakdown = score_candidate_composite(
            c["name"],
            collisions=colls,
            required_surfaces=required_surfaces,
            dictation_info=dict_info,
            reviews=all_reviews,
            taste_rules=taste_rules,
            tone_profile=tone_profile,
            max_syllables=max_syllables,
        )
        taste_delta, taste_reasons = model.adjustment(
            c["name"], generator_name=str(c.get("generator_name") or "")
        )
        eval_bonus = 0.0
        if isinstance(eval_info.get("composite_score"), (int, float)):
            eval_bonus = (float(eval_info["composite_score"]) - 50.0) * 0.15
        soft_penalty = -3.0 if c["stage_status"] == "verified_soft" else 0.0
        queue_score = round(
            max(
                0.0, min(100.0, breakdown.composite_score + taste_delta + eval_bonus + soft_penalty)
            ),
            2,
        )
        receipts = {
            surface: {
                "status": info.get("status", "unknown"),
                "url": (info.get("evidence") or {}).get("url")
                if isinstance(info.get("evidence"), dict)
                else None,
            }
            for surface, info in sorted(colls.items())
        }
        scored_items.append(
            {
                "id": c["id"],
                "name": c["name"],
                "normalized_name": norm,
                "queue_score": queue_score,
                "base_score": breakdown.composite_score,
                "quality_score": breakdown.quality_score,
                "dictation_score": breakdown.dictation_score,
                "feedback_score": breakdown.feedback_alignment_score,
                "taste_delta": taste_delta,
                "stage_status": c["stage_status"],
                "generator_name": c.get("generator_name") or "",
                "length": len(c["name"]),
                "syllables": int(meta.get("syllables") or estimate_syllables(c["name"])),
                "meaning": meaning,
                "origin": origin,
                "domain": domain,
                "rationale": rationale,
                "receipts": receipts,
                "dictation": dict_info or {"status": "not_tested"},
                "signals": [*breakdown.notes, *taste_reasons],
            }
        )

    scored_items.sort(
        key=lambda item: (
            -item["queue_score"],
            item["stage_status"] != "verified_clean",
            item["length"],
            item["normalized_name"],
        )
    )

    waiting_count = len(scored_items)
    visible = scored_items[:limit] if limit > 0 else scored_items
    moved_count = 0
    for idx, item in enumerate(visible, start=1):
        item["rank"] = idx
        if prev_ranks is not None and item["normalized_name"] in prev_ranks:
            delta = prev_ranks[item["normalized_name"]] - idx
            item["rank_delta"] = delta
            if delta != 0:
                moved_count += 1
        else:
            item["rank_delta"] = 0

    stats = _compute_stats(
        store,
        project,
        waiting_count=waiting_count,
        reviews=all_reviews,
        model_diag=model.diagnostics.as_dict(),
    )
    return {
        "project": {
            "slug": project["slug"],
            "domain_profile": project["domain_profile"],
            "status": project["status"],
            "description": str((project.get("brief_json") or {}).get("description") or ""),
        },
        "reason_tags": [{"id": k, "label": label} for k, label in REASON_TAG_CHOICES],
        "stats": stats,
        "queue": visible,
        "moved_count": moved_count,
    }


def submit_answer(
    store: StorageAdapter,
    project_slug: str,
    *,
    name: str,
    action: str,
    reason_tags: list[str] | None = None,
    feedback_note: str = "",
    limit: int = 100,
) -> dict[str, Any]:
    """Record a review answer immediately, permanently exclude the name, and re-rank."""
    project = store.get_project(project_slug)
    if project is None:
        raise ValueError(f"Unknown project: {project_slug!r}")
    verdict = ACTION_TO_VERDICT.get(action.strip().lower())
    if verdict is None:
        raise ValueError(f"Invalid action {action!r}; use like, maybe, or no")

    clean_tags = [
        t.strip().lower()
        for t in (reason_tags or [])
        if isinstance(t, str) and t.strip().lower() in VALID_REASON_TAGS
    ]
    before = get_ranked_queue(store, project_slug, limit=max(limit, 100))
    prev_ranks = {item["normalized_name"]: item["rank"] for item in before["queue"]}

    recorded = store.record_review(
        project["id"],
        name.strip(),
        verdict,
        reason_tags=clean_tags,
        feedback_note=feedback_note.strip(),
    )
    after = get_ranked_queue(
        store,
        project_slug,
        limit=limit,
        prev_ranks=prev_ranks,
    )
    return {
        "recorded": {
            "id": recorded["id"],
            "name": recorded["name"],
            "verdict": recorded["verdict"],
            "reason_tags": recorded["reason_tags"],
            "feedback_note": recorded["feedback_note"],
        },
        **after,
    }


def undo_answer(
    store: StorageAdapter,
    project_slug: str,
    *,
    review_id: str | None = None,
    name: str | None = None,
    restore_stage_status: str = "verified_clean",
    limit: int = 100,
) -> dict[str, Any]:
    """Revert a recorded review in storage and return the refreshed ranked queue."""
    project = store.get_project(project_slug)
    if project is None:
        raise ValueError(f"Unknown project: {project_slug!r}")
    deleted = store.delete_review(
        project["id"],
        review_id=review_id,
        name=name,
        restore_stage_status=restore_stage_status,
    )
    if deleted is None:
        raise ValueError("No review found to undo")
    after = get_ranked_queue(store, project_slug, limit=limit)
    return {"undone": deleted, **after}


def get_shortlist_candidates(
    store: StorageAdapter,
    project_slug: str,
    *,
    limit: int = 200,
) -> dict[str, Any]:
    """Return every valid, non-rejected liked/shortlisted/maybe candidate for comparison."""
    project = store.get_project(project_slug)
    if project is None:
        raise ValueError(f"Unknown project: {project_slug!r}")

    project_id = project["id"]
    profile = load_profile(project["domain_profile"])
    required_surfaces = profile.profile_surfaces() or ["pypi", "npm", "crates", "github"]

    reviews = store.list_reviews(project_id)
    latest_by_norm: dict[str, dict[str, Any]] = {}
    for rev in reviews:
        norm = str(rev.get("normalized_name") or "").strip().lower()
        if norm and norm not in latest_by_norm:
            latest_by_norm[norm] = rev

    positive_revs = [
        rev
        for rev in latest_by_norm.values()
        if str(rev.get("verdict") or "").strip().lower() in POSITIVE_VERDICTS
    ]
    if not positive_revs:
        return {"project": project_slug, "count": 0, "candidates": []}

    cands_by_id = {c["id"]: c for c in store.list_candidates(project_id)}
    cand_ids = [str(r["candidate_id"]) for r in positive_revs if r.get("candidate_id")]
    norms = [str(r["normalized_name"]).strip().lower() for r in positive_revs]
    collisions_map = store.get_collisions_by_names(norms)
    dictation_map = store.get_dictation_by_candidates(set(cand_ids))
    evals_map = store.get_latest_evaluations(cand_ids)

    tier_order = {"locked": 0, "liked": 1, "like": 1, "shortlisted": 2, "shortlist": 2, "maybe": 3}
    items: list[dict[str, Any]] = []
    for rev in positive_revs:
        norm = str(rev["normalized_name"]).strip().lower()
        cid = str(rev.get("candidate_id") or "")
        cand = cands_by_id.get(cid) or {}
        colls = collisions_map.get(norm, {})
        if _has_blocking_collision(colls, required_surfaces):
            continue
        eval_info = evals_map.get(cid) or {}
        rationale = str(eval_info.get("rationale") or "").strip()
        meta = cand.get("generation_meta") or {}
        meaning, origin, domain = _extract_meaning_and_origin(meta, rationale)
        receipts = {
            surface: {
                "status": info.get("status", "unknown"),
                "url": (info.get("evidence") or {}).get("url")
                if isinstance(info.get("evidence"), dict)
                else None,
            }
            for surface, info in sorted(colls.items())
        }
        verdict = str(rev.get("verdict") or "").strip().lower()
        items.append(
            {
                "id": cid,
                "name": str(rev.get("name") or cand.get("name") or norm),
                "normalized_name": norm,
                "verdict": verdict,
                "reviewed_at": rev.get("reviewed_at"),
                "feedback_note": str(rev.get("feedback_note") or ""),
                "reason_tags": list(rev.get("reason_tags") or []),
                "length": len(str(rev.get("name") or norm)),
                "syllables": int(
                    meta.get("syllables") or estimate_syllables(str(rev.get("name") or norm))
                ),
                "meaning": meaning,
                "origin": origin,
                "domain": domain,
                "rationale": rationale,
                "receipts": receipts,
                "dictation": dictation_map.get(cid) or {"status": "not_tested"},
                "stage_status": str(cand.get("stage_status") or ""),
                "_tier": tier_order.get(verdict, 9),
            }
        )

    items.sort(key=lambda x: (x["_tier"], x["normalized_name"]))
    for item in items:
        item.pop("_tier", None)
    visible = items[:limit] if limit > 0 else items
    return {"project": project_slug, "count": len(items), "candidates": visible}


def list_projects_summary(store: StorageAdapter) -> list[dict[str, Any]]:
    projects = store.list_projects()
    summary: list[dict[str, Any]] = []
    for proj in reversed(projects):
        counts = store.project_counts(proj["id"])
        reviewed = store.get_reviewed_names(proj["id"])
        ready = store.list_candidates(proj["id"], stage_statuses=list(QUEUE_READY_STATUSES))
        unreviewed = [c for c in ready if c["normalized_name"] not in reviewed]
        evals_map = store.get_latest_evaluations([c["id"] for c in unreviewed])
        waiting = sum(1 for c in unreviewed if _has_meaning_evaluation(evals_map.get(c["id"])))
        summary.append(
            {
                "slug": proj["slug"],
                "domain_profile": proj["domain_profile"],
                "status": proj["status"],
                "waiting_count": waiting,
                "reviewed_count": len(reviewed),
                "total_candidates": sum(counts.values()),
            }
        )
    return summary


class ContinuousSweepLoop:
    """Background daemon that keeps active projects stocked with verified survivors."""

    def __init__(
        self,
        store: StorageAdapter,
        *,
        project_slug: str | None = None,
        min_buffer: int = 80,
        interval_seconds: float = 120.0,
        verify_batch: int = 40,
    ) -> None:
        self.store = store
        self.project_slug = project_slug
        self.min_buffer = min_buffer
        self.interval_seconds = interval_seconds
        self.verify_batch = verify_batch
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="novel-name-sweep-loop", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)

    def run_once(self) -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        if self.project_slug:
            proj = self.store.get_project(self.project_slug)
            targets = [proj] if proj else []
        else:
            targets = [
                p for p in reversed(self.store.list_projects()) if p.get("status") == "active"
            ][:1]
        for proj in targets:
            slug = proj["slug"]
            queue_data = get_ranked_queue(self.store, slug, limit=1)
            waiting = int(queue_data["stats"]["waiting_count"])
            if waiting >= self.min_buffer:
                results.append({"project": slug, "skipped": True, "waiting": waiting})
                continue
            try:
                gen = pipeline.run_generation(self.store, slug)
                ver = pipeline.run_verification(self.store, slug, limit=self.verify_batch)
                results.append(
                    {
                        "project": slug,
                        "skipped": False,
                        "generated": gen.get("inserted", 0),
                        "verified": ver.get("checked", 0),
                    }
                )
            except Exception as exc:
                LOGGER.warning("Background sweep cycle failed for %s: %s", slug, exc)
                results.append({"project": slug, "error": str(exc)})
        return results

    def _run(self) -> None:
        while not self._stop.is_set():
            self.run_once()
            self._stop.wait(self.interval_seconds)
