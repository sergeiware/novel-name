"""SQLAlchemy 2.0 Core StorageAdapter supporting SQLite and Postgres."""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Connection,
    Engine,
    and_,
    bindparam,
    create_engine,
    delete,
    func,
    insert,
    select,
    text,
    update,
)
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateSchema

from naming_engine.models import (
    REVIEW_VERDICTS,
    CandidateSeed,
    CollisionResult,
    Ranking,
    TasteRule,
)
from naming_engine.profiles import deep_merge
from naming_engine.storage.schema import (
    agent_evaluations,
    candidate_rankings,
    candidates,
    collision_cache,
    corpus_sources,
    dictation_checks,
    feedback_history,
    generation_runs,
    human_reviews,
    lexical_corpus,
    metadata,
    projects,
    stage_checkpoints,
    taste_rules,
)

if TYPE_CHECKING:
    from naming_engine.dictation import DictationResult

NOT_TESTED = {"status": "not_tested"}


def data_dir() -> Path:
    xdg = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(xdg) / "novel-name"


def default_db_url() -> str:
    env_url = os.environ.get("NAMING_DB_URL")
    if env_url:
        return env_url
    db_path = data_dir() / "naming.db"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    return f"sqlite:///{db_path}"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _as_utc(dt: datetime) -> datetime:
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=UTC)


class StorageAdapter:
    """Unified relational storage adapter for SQLite and Postgres."""

    def __init__(self, db_url: str | None = None, schema: str | None = None) -> None:
        self.db_url = db_url or default_db_url()
        parsed = make_url(self.db_url)
        self.dialect = parsed.get_backend_name()
        self.schema = (
            schema or os.environ.get("NAMING_DB_SCHEMA") or "naming"
            if self.dialect == "postgresql"
            else None
        )
        connect_args: dict[str, Any] = {}
        if self.dialect == "sqlite":
            connect_args["check_same_thread"] = False
            if parsed.database and parsed.database != ":memory:":
                Path(parsed.database).parent.mkdir(parents=True, exist_ok=True)
        self.engine: Engine = create_engine(self.db_url, connect_args=connect_args, future=True)
        if self.schema:
            self.engine = self.engine.execution_options(schema_translate_map={None: self.schema})

    def init_db(self) -> None:
        if self.schema:
            with self.engine.begin() as conn:
                exists = conn.execute(
                    text("SELECT 1 FROM information_schema.schemata WHERE schema_name = :schema"),
                    {"schema": self.schema},
                ).scalar()
                if exists is None:
                    conn.execute(CreateSchema(self.schema, if_not_exists=True))
        metadata.create_all(self.engine)

    def create_project(
        self,
        slug: str,
        domain_profile: str,
        brief: dict[str, Any] | None,
        *,
        status: str = "active",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.engine.begin() as conn:
            existing = (
                conn.execute(select(projects).where(projects.c.slug == slug)).mappings().first()
            )
            if existing:
                changes: dict[str, Any] = {"domain_profile": domain_profile, "status": status}
                if brief is not None:
                    changes["brief_json"] = brief
                conn.execute(
                    update(projects).where(projects.c.id == existing["id"]).values(**changes)
                )
                return {**existing, **changes}
            project_id = str(uuid.uuid4())
            row = {
                "id": project_id,
                "slug": slug,
                "domain_profile": domain_profile,
                "brief_json": brief if brief is not None else {},
                "status": status,
                "created_at": now,
            }
            conn.execute(insert(projects).values(**row))
            return row

    def merge_project_brief(self, slug: str, patch: dict[str, Any]) -> dict[str, Any] | None:
        with self.engine.begin() as conn:
            # Serialize read/merge/write even on SQLite, which has no SELECT FOR UPDATE.
            if self.dialect == "sqlite":
                conn.exec_driver_sql("BEGIN IMMEDIATE")
            row = (
                conn.execute(select(projects).where(projects.c.slug == slug).with_for_update())
                .mappings()
                .first()
            )
            if row is None:
                return None
            brief = deep_merge(row["brief_json"], patch)
            if brief != row["brief_json"]:
                conn.execute(
                    update(projects).where(projects.c.id == row["id"]).values(brief_json=brief)
                )
            return brief

    def get_project(self, slug: str) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(select(projects).where(projects.c.slug == slug)).mappings().first()
            return dict(row) if row else None

    def list_projects(self) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = (
                conn.execute(select(projects).order_by(projects.c.created_at.asc()))
                .mappings()
                .all()
            )
            return [dict(r) for r in rows]

    def create_generation_run(
        self,
        project_id: str,
        generators: list[str],
        config: dict[str, Any],
        raw_count: int,
        filtered_count: int,
    ) -> str:
        run_id = str(uuid.uuid4())
        with self.engine.begin() as conn:
            conn.execute(
                insert(generation_runs).values(
                    id=run_id,
                    project_id=project_id,
                    generators_json=generators,
                    config_json=config,
                    raw_count=raw_count,
                    filtered_count=filtered_count,
                    created_at=_utc_now(),
                )
            )
        return run_id

    def upsert_candidates(
        self,
        project_id: str,
        seeds: list[tuple[CandidateSeed, float | None]],
        *,
        run_id: str | None = None,
        stage_status: str = "filtered",
        rankings: dict[str, Ranking] | None = None,
    ) -> int:
        """Add new names, and refresh the ranking of names that already exist."""
        if not seeds:
            return 0
        now = _utc_now()
        inserted = 0
        with self.engine.begin() as conn:
            existing_rows = (
                conn.execute(
                    select(candidates.c.normalized_name).where(
                        candidates.c.project_id == project_id
                    )
                )
                .scalars()
                .all()
            )
            existing = set(existing_rows)
            to_insert: list[dict[str, Any]] = []
            for seed, phonetic_score in seeds:
                norm = seed.normalized_name
                if norm in existing:
                    continue
                existing.add(norm)
                to_insert.append(
                    {
                        "id": str(uuid.uuid4()),
                        "project_id": project_id,
                        "run_id": run_id,
                        "name": seed.name,
                        "normalized_name": norm,
                        "generator_name": seed.generator_name,
                        "generation_meta": seed.generation_meta,
                        "stage_status": stage_status,
                        "phonetic_score": phonetic_score,
                        "created_at": now,
                    }
                )
            if to_insert:
                conn.execute(insert(candidates), to_insert)
                inserted = len(to_insert)
            if rankings:
                self._replace_rankings(conn, project_id, rankings)
        return inserted

    def _replace_rankings(
        self, conn: Connection, project_id: str, rankings: dict[str, Ranking]
    ) -> None:
        ids = conn.execute(
            select(candidates.c.normalized_name, candidates.c.id).where(
                candidates.c.project_id == project_id
            )
        ).all()
        rows = [
            {
                "candidate_id": cand_id,
                "rank_score": rankings[name].score,
                "relevance": rankings[name].relevance,
                "length_fit": rankings[name].length_fit,
            }
            for name, cand_id in ids
            if name in rankings
        ]
        conn.execute(
            delete(candidate_rankings).where(candidate_rankings.c.candidate_id == bindparam("cid")),
            [{"cid": row["candidate_id"]} for row in rows],
        )
        conn.execute(insert(candidate_rankings), rows)

    def record_dictation(self, candidate_id: str, result: DictationResult) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                delete(dictation_checks).where(dictation_checks.c.candidate_id == candidate_id)
            )
            conn.execute(
                insert(dictation_checks).values(
                    candidate_id=candidate_id,
                    status=result.status,
                    heard=result.heard,
                    total=result.total,
                    pass_share=result.pass_share,
                    engine=result.engine,
                    misheard_json=result.misheard,
                    checked_at=_utc_now(),
                )
            )

    def _dictation_by_candidate(self, candidate_ids: set[str]) -> dict[str, dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = conn.execute(select(dictation_checks)).mappings().all()
        return {
            row["candidate_id"]: {
                "status": row["status"],
                "heard": row["heard"],
                "total": row["total"],
                "pass_share": row["pass_share"],
                "engine": row["engine"],
                "misheard": row["misheard_json"],
            }
            for row in rows
            if row["candidate_id"] in candidate_ids
        }

    def list_candidates(
        self,
        project_id: str,
        *,
        stage_statuses: list[str] | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        stmt = (
            select(
                candidates,
                candidate_rankings.c.rank_score,
                candidate_rankings.c.relevance,
                candidate_rankings.c.length_fit,
            )
            .outerjoin(candidate_rankings, candidate_rankings.c.candidate_id == candidates.c.id)
            .where(candidates.c.project_id == project_id)
        )
        if stage_statuses:
            stmt = stmt.where(candidates.c.stage_status.in_(stage_statuses))
        stmt = stmt.order_by(
            candidate_rankings.c.rank_score.desc().nullslast(),
            candidates.c.phonetic_score.desc().nullslast(),
            candidates.c.normalized_name.asc(),
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        with self.engine.connect() as conn:
            return [dict(r) for r in conn.execute(stmt).mappings().all()]

    def get_candidate_by_name(self, project_id: str, name: str) -> dict[str, Any] | None:
        norm = name.strip().lower()
        with self.engine.connect() as conn:
            row = (
                conn.execute(
                    select(candidates).where(
                        and_(
                            candidates.c.project_id == project_id,
                            candidates.c.normalized_name == norm,
                        )
                    )
                )
                .mappings()
                .first()
            )
            return dict(row) if row else None

    def update_candidate_status(self, candidate_id: str, stage_status: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                update(candidates)
                .where(candidates.c.id == candidate_id)
                .values(stage_status=stage_status)
            )

    def get_cached_collisions(
        self,
        normalized_names: list[str],
        surfaces: list[str],
        *,
        now: datetime | None = None,
    ) -> dict[tuple[str, str], CollisionResult]:
        if not normalized_names or not surfaces:
            return {}
        cutoff = now or _utc_now()
        found: dict[tuple[str, str], CollisionResult] = {}
        with self.engine.connect() as conn:
            for offset in range(0, len(normalized_names), 400):
                batch = normalized_names[offset : offset + 400]
                rows = (
                    conn.execute(
                        select(collision_cache).where(
                            and_(
                                collision_cache.c.normalized_name.in_(batch),
                                collision_cache.c.surface.in_(surfaces),
                            )
                        )
                    )
                    .mappings()
                    .all()
                )
                for row in rows:
                    expires = _as_utc(row["expires_at"])
                    if expires <= cutoff:
                        continue
                    key = (row["normalized_name"], row["surface"])
                    found[key] = CollisionResult(
                        normalized_name=row["normalized_name"],
                        surface=row["surface"],
                        status=row["status"],
                        evidence=dict(row["evidence_json"] or {}),
                        from_cache=True,
                        checked_at=_as_utc(row["checked_at"]),
                        expires_at=expires,
                    )
        return found

    def put_cached_collisions(self, results: list[CollisionResult]) -> None:
        if not results:
            return
        with self.engine.begin() as conn:
            for res in results:
                if res.checked_at is None or res.expires_at is None:
                    continue
                conn.execute(
                    delete(collision_cache).where(
                        and_(
                            collision_cache.c.normalized_name == res.normalized_name,
                            collision_cache.c.surface == res.surface,
                        )
                    )
                )
                conn.execute(
                    insert(collision_cache).values(
                        normalized_name=res.normalized_name,
                        surface=res.surface,
                        status=res.status,
                        evidence_json=res.evidence,
                        checked_at=res.checked_at,
                        expires_at=res.expires_at,
                    )
                )

    def add_taste_rule(
        self,
        polarity: str,
        rule_type: str,
        pattern_or_text: str,
        *,
        scope: str = "global",
        project_id: str | None = None,
    ) -> TasteRule:
        rule_id = str(uuid.uuid4())
        with self.engine.begin() as conn:
            existing = (
                conn.execute(
                    select(taste_rules).where(
                        and_(
                            taste_rules.c.scope == scope,
                            taste_rules.c.project_id == project_id,
                            taste_rules.c.polarity == polarity,
                            taste_rules.c.rule_type == rule_type,
                            taste_rules.c.pattern_or_text == pattern_or_text,
                        )
                    )
                )
                .mappings()
                .first()
            )
            if existing:
                return TasteRule(**dict(existing))
            conn.execute(
                insert(taste_rules).values(
                    id=rule_id,
                    project_id=project_id,
                    scope=scope,
                    polarity=polarity,
                    rule_type=rule_type,
                    pattern_or_text=pattern_or_text,
                )
            )
        return TasteRule(
            id=rule_id,
            project_id=project_id,
            scope=scope,
            polarity=polarity,
            rule_type=rule_type,
            pattern_or_text=pattern_or_text,
        )

    def get_taste_rules(self, project_id: str | None = None) -> list[TasteRule]:
        with self.engine.connect() as conn:
            if project_id:
                stmt = select(taste_rules).where(
                    (taste_rules.c.scope == "global") | (taste_rules.c.project_id == project_id)
                )
            else:
                stmt = select(taste_rules).where(taste_rules.c.scope == "global")
            rows = conn.execute(stmt).mappings().all()
            return [TasteRule(**dict(r)) for r in rows]

    def record_review(
        self,
        project_id: str,
        name: str,
        verdict: str,
        *,
        reason_tags: list[str] | None = None,
        feedback_note: str = "",
        batch_id: str | None = None,
        entered_by: str = "user",
    ) -> dict[str, Any]:
        if verdict not in REVIEW_VERDICTS:
            raise ValueError(f"Invalid verdict {verdict!r}; expected one of {REVIEW_VERDICTS}")
        cand = self.get_candidate_by_name(project_id, name)
        if cand is None:
            self.upsert_candidates(
                project_id,
                [(CandidateSeed(name=name, generator_name="manual_review"), None)],
                stage_status="reviewed",
            )
            cand = self.get_candidate_by_name(project_id, name)
            assert cand is not None
        review_id = str(uuid.uuid4())
        now = _utc_now()
        tags = list(reason_tags or [])
        clean_actor = (entered_by or "user").strip().lower()
        if clean_actor != "user" and not any(str(t).startswith("source:") for t in tags):
            tags.append(f"source:{clean_actor}")
        row = {
            "id": review_id,
            "candidate_id": cand["id"],
            "verdict": verdict,
            "reason_tags": tags,
            "feedback_note": feedback_note,
            "batch_id": batch_id,
            "reviewed_at": now,
        }
        with self.engine.begin() as conn:
            conn.execute(insert(human_reviews).values(**row))
            if verdict == "rejected" or cand["stage_status"] not in (
                "verified_clean",
                "verified_soft",
            ):
                conn.execute(
                    update(candidates)
                    .where(candidates.c.id == cand["id"])
                    .values(stage_status=f"reviewed:{verdict}")
                )
        return {
            **row,
            "entered_by": clean_actor,
            "name": cand["name"],
            "normalized_name": cand["normalized_name"],
        }

    def delete_review(
        self,
        project_id: str,
        *,
        review_id: str | None = None,
        name: str | None = None,
        restore_stage_status: str = "verified_clean",
    ) -> dict[str, Any] | None:
        """Delete a human review and restore candidate stage_status when no reviews remain."""
        stmt = (
            select(
                human_reviews.c.id,
                human_reviews.c.candidate_id,
                human_reviews.c.verdict,
                candidates.c.name,
                candidates.c.normalized_name,
                candidates.c.stage_status,
            )
            .join(candidates, human_reviews.c.candidate_id == candidates.c.id)
            .where(candidates.c.project_id == project_id)
        )
        if review_id:
            stmt = stmt.where(human_reviews.c.id == review_id)
        elif name:
            stmt = stmt.where(candidates.c.normalized_name == name.strip().lower())
        stmt = stmt.order_by(human_reviews.c.reviewed_at.desc()).limit(1)

        with self.engine.begin() as conn:
            target = conn.execute(stmt).mappings().first()
            if target is None:
                return None
            conn.execute(delete(human_reviews).where(human_reviews.c.id == target["id"]))
            remaining = conn.execute(
                select(func.count())
                .select_from(human_reviews)
                .where(human_reviews.c.candidate_id == target["candidate_id"])
            ).scalar_one()
            restored_status = str(target["stage_status"])
            if remaining == 0 and restored_status.startswith("reviewed:"):
                safe_restore = (
                    restore_stage_status
                    if restore_stage_status in ("verified_clean", "verified_soft")
                    else "verified_clean"
                )
                conn.execute(
                    update(candidates)
                    .where(candidates.c.id == target["candidate_id"])
                    .values(stage_status=safe_restore)
                )
                restored_status = safe_restore
        return {
            "id": str(target["id"]),
            "candidate_id": str(target["candidate_id"]),
            "name": str(target["name"]),
            "normalized_name": str(target["normalized_name"]),
            "verdict": str(target["verdict"]),
            "restored_stage_status": restored_status,
        }

    def get_reviewed_names(
        self,
        project_id: str,
        *,
        verdicts: tuple[str, ...] | None = None,
        all_projects: bool = False,
    ) -> set[str]:
        stmt = select(candidates.c.normalized_name).join(
            human_reviews, human_reviews.c.candidate_id == candidates.c.id
        )
        if not all_projects:
            stmt = stmt.where(candidates.c.project_id == project_id)
        if verdicts:
            stmt = stmt.where(human_reviews.c.verdict.in_(verdicts))
        with self.engine.connect() as conn:
            return set(conn.execute(stmt).scalars().all())

    def list_reviews(self, project_id: str) -> list[dict[str, Any]]:
        stmt = (
            select(
                human_reviews.c.id,
                human_reviews.c.candidate_id,
                candidates.c.name,
                candidates.c.normalized_name,
                human_reviews.c.verdict,
                human_reviews.c.reason_tags,
                human_reviews.c.feedback_note,
                human_reviews.c.batch_id,
                human_reviews.c.reviewed_at,
            )
            .join(candidates, human_reviews.c.candidate_id == candidates.c.id)
            .where(candidates.c.project_id == project_id)
            .order_by(human_reviews.c.reviewed_at.desc())
        )
        with self.engine.connect() as conn:
            rows = [dict(r) for r in conn.execute(stmt).mappings().all()]
        for r in rows:
            tags = [str(t) for t in (r.get("reason_tags") or [])]
            src = next((t.split(":", 1)[1] for t in tags if t.startswith("source:")), None)
            if src:
                r["entered_by"] = src
            else:
                note = str(r.get("feedback_note") or "")
                if note.startswith(("Backfilled ", "Rejected in Round ")) or (
                    "lazy 1-letter riff" in note
                ):
                    r["entered_by"] = "agent_bulk"
                else:
                    r["entered_by"] = "user"
        return rows

    def list_all_reviews(self) -> list[dict[str, Any]]:
        """Return all human reviews across every project, newest first."""
        stmt = (
            select(
                human_reviews.c.id,
                human_reviews.c.candidate_id,
                candidates.c.project_id,
                candidates.c.name,
                candidates.c.normalized_name,
                candidates.c.generator_name,
                human_reviews.c.verdict,
                human_reviews.c.reason_tags,
                human_reviews.c.feedback_note,
                human_reviews.c.batch_id,
                human_reviews.c.reviewed_at,
            )
            .join(candidates, human_reviews.c.candidate_id == candidates.c.id)
            .order_by(human_reviews.c.reviewed_at.desc())
        )
        with self.engine.connect() as conn:
            rows = [dict(r) for r in conn.execute(stmt).mappings().all()]
        for r in rows:
            tags = [str(t) for t in (r.get("reason_tags") or [])]
            src = next((t.split(":", 1)[1] for t in tags if t.startswith("source:")), None)
            if src:
                r["entered_by"] = src
            else:
                note = str(r.get("feedback_note") or "")
                if note.startswith(("Backfilled ", "Rejected in Round ")) or (
                    "lazy 1-letter riff" in note
                ):
                    r["entered_by"] = "agent_bulk"
                else:
                    r["entered_by"] = "user"
        return rows

    def record_evaluation(
        self,
        candidate_id: str,
        model_id: str,
        composite_score: float,
        rubric_scores: dict[str, Any],
        rationale: str,
    ) -> str:
        rationale = rationale.strip()
        if not rationale:
            raise ValueError("Rationale must not be blank.")
        eval_id = str(uuid.uuid4())
        with self.engine.begin() as conn:
            conn.execute(
                insert(agent_evaluations).values(
                    id=eval_id,
                    candidate_id=candidate_id,
                    model_id=model_id,
                    composite_score=composite_score,
                    rubric_scores=rubric_scores,
                    rationale=rationale,
                    evaluated_at=_utc_now(),
                )
            )
        return eval_id

    def get_latest_evaluations(self, candidate_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Return the latest agent evaluation row for each requested candidate."""
        ids = list(candidate_ids)
        if not ids:
            return {}
        stmt = (
            select(
                agent_evaluations.c.candidate_id,
                agent_evaluations.c.model_id,
                agent_evaluations.c.composite_score,
                agent_evaluations.c.rubric_scores,
                agent_evaluations.c.rationale,
                agent_evaluations.c.evaluated_at,
            )
            .where(agent_evaluations.c.candidate_id.in_(ids))
            .order_by(agent_evaluations.c.evaluated_at.desc())
        )
        latest: dict[str, dict[str, Any]] = {}
        with self.engine.connect() as conn:
            for row in conn.execute(stmt).mappings().all():
                cid = str(row["candidate_id"])
                if cid not in latest:
                    latest[cid] = dict(row)
        return latest

    def get_candidate_rationales(self, candidate_ids: list[str]) -> dict[str, str]:
        """Return the latest nonblank evaluation rationale for each requested candidate."""
        if not candidate_ids:
            return {}
        stmt = (
            select(agent_evaluations.c.candidate_id, agent_evaluations.c.rationale)
            .where(agent_evaluations.c.candidate_id.in_(candidate_ids))
            .order_by(agent_evaluations.c.evaluated_at.desc(), agent_evaluations.c.id.desc())
        )
        rationales: dict[str, str] = {}
        with self.engine.connect() as conn:
            for candidate_id, rationale in conn.execute(stmt):
                if rationale.strip():
                    rationales.setdefault(candidate_id, rationale)
        return rationales

    def get_survivors(
        self,
        project_id: str,
        *,
        limit: int | None = 50,
        include_skipped: bool = False,
        include_soft: bool = True,
    ) -> list[dict[str, Any]]:
        """Collision-free candidates, best first, each with its dictation result."""
        excluded_verdicts = (
            ("rejected", "locked")
            if include_skipped
            else (
                "rejected",
                "batch_skipped",
                "locked",
            )
        )
        excluded = self.get_reviewed_names(project_id, verdicts=excluded_verdicts)
        statuses = ["verified_clean", "verified_soft"] if include_soft else ["verified_clean"]
        cands = self.list_candidates(project_id, stage_statuses=statuses)
        kept = [c for c in cands if c["normalized_name"] not in excluded]
        # list_candidates already sorted by rank, and this sort keeps that order.
        kept.sort(key=lambda c: c["stage_status"] != "verified_clean")
        selected = kept[:limit]
        norms = [c["normalized_name"] for c in selected]
        collisions_by_name: dict[str, dict[str, Any]] = {}
        if norms:
            with self.engine.connect() as conn:
                rows = (
                    conn.execute(
                        select(collision_cache).where(collision_cache.c.normalized_name.in_(norms))
                    )
                    .mappings()
                    .all()
                )
                for row in rows:
                    collisions_by_name.setdefault(row["normalized_name"], {})[row["surface"]] = {
                        "status": row["status"],
                        "evidence": row["evidence_json"],
                    }
        dictated = self._dictation_by_candidate({c["id"] for c in selected})
        for c in selected:
            c["dictation"] = dictated.get(c["id"], dict(NOT_TESTED))
            c["ready_for_review"] = c["dictation"]["status"] == "passed"
            c["collisions"] = collisions_by_name.get(c["normalized_name"], {})
        return selected

    def project_counts(self, project_id: str) -> dict[str, int]:
        with self.engine.connect() as conn:
            rows = conn.execute(
                select(candidates.c.stage_status, func.count())
                .where(candidates.c.project_id == project_id)
                .group_by(candidates.c.stage_status)
            ).all()
        return {str(status): int(count) for status, count in rows}

    def add_feedback(
        self,
        verbatim_text: str,
        *,
        project_id: str | None = None,
        session_id: str | None = None,
        client: str | None = None,
        source_ref: str | None = None,
        target_scope: str = "global",
        extracted_rules: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        cleaned = verbatim_text.strip()
        if not cleaned:
            raise ValueError("verbatim_text must not be blank.")
        row = {
            "id": str(uuid.uuid4()),
            "project_id": project_id,
            "session_id": session_id,
            "client": client,
            "source_ref": source_ref,
            "target_scope": target_scope,
            "verbatim_text": cleaned,
            "extracted_rules_json": list(extracted_rules or []),
            "recorded_at": _utc_now(),
        }
        with self.engine.begin() as conn:
            conn.execute(insert(feedback_history).values(**row))
        return row

    def list_feedback(
        self,
        *,
        project_id: str | None = None,
        limit: int | None = 50,
    ) -> list[dict[str, Any]]:
        stmt = select(feedback_history)
        if project_id is not None:
            stmt = stmt.where(
                (feedback_history.c.project_id == project_id)
                | (feedback_history.c.project_id.is_(None))
            )
        stmt = stmt.order_by(feedback_history.c.recorded_at.desc())
        if limit is not None:
            stmt = stmt.limit(limit)
        with self.engine.connect() as conn:
            return [dict(r) for r in conn.execute(stmt).mappings().all()]

    def get_collisions_by_names(self, normalized_names: list[str]) -> dict[str, dict[str, Any]]:
        if not normalized_names:
            return {}
        collisions_by_name: dict[str, dict[str, Any]] = {}
        with self.engine.connect() as conn:
            for offset in range(0, len(normalized_names), 400):
                batch = normalized_names[offset : offset + 400]
                rows = (
                    conn.execute(
                        select(collision_cache).where(collision_cache.c.normalized_name.in_(batch))
                    )
                    .mappings()
                    .all()
                )
                for row in rows:
                    collisions_by_name.setdefault(row["normalized_name"], {})[row["surface"]] = {
                        "status": row["status"],
                        "evidence": row["evidence_json"],
                    }
        return collisions_by_name

    def get_dictation_by_candidates(self, candidate_ids: set[str]) -> dict[str, dict[str, Any]]:
        return self._dictation_by_candidate(candidate_ids)

    def update_candidate_rankings(self, project_id: str, rankings: dict[str, Ranking]) -> None:
        if not rankings:
            return
        with self.engine.begin() as conn:
            self._replace_rankings(conn, project_id, rankings)

    def upsert_lexical_entries(
        self,
        entries: list[dict[str, Any]],
        *,
        chunk_size: int = 1000,
    ) -> int:
        """Bulk upsert lexical_corpus rows into the shared SQLite/Postgres store."""
        if not entries:
            return 0
        now = _utc_now()
        deduped: dict[tuple[str, str, str], dict[str, Any]] = {}
        for item in entries:
            word = str(item.get("word") or "").strip().lower()
            source = str(item.get("source") or "").strip()
            language = str(item.get("language") or "en").strip().lower()
            if not word or not source:
                continue
            deduped[(word, source, language)] = {
                "word": word,
                "source": source,
                "language": language,
                "meaning": str(item.get("meaning") or "")[:300],
                "sound_spelling": str(item.get("sound_spelling") or "")[:120],
                "license": str(item.get("license") or ""),
                "field": str(item.get("field") or "general").strip().lower() or "general",
                "pos": str(item.get("pos") or "").strip().lower(),
                "roots_json": dict(item.get("roots_json") or {}),
                "synced_at": item.get("synced_at") or now,
            }
        rows = list(deduped.values())
        if not rows:
            return 0

        if self.dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as dialect_insert
        else:
            from sqlalchemy.dialects.sqlite import insert as dialect_insert

        with self.engine.begin() as conn:
            for offset in range(0, len(rows), chunk_size):
                batch = rows[offset : offset + chunk_size]
                stmt = dialect_insert(lexical_corpus).values(batch)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["word", "source", "language"],
                    set_={
                        "meaning": stmt.excluded.meaning,
                        "sound_spelling": stmt.excluded.sound_spelling,
                        "license": stmt.excluded.license,
                        "field": stmt.excluded.field,
                        "pos": stmt.excluded.pos,
                        "roots_json": stmt.excluded.roots_json,
                        "synced_at": stmt.excluded.synced_at,
                    },
                )
                conn.execute(stmt)
        return len(rows)

    def replace_lexical_source(
        self,
        source: str,
        entries: list[dict[str, Any]],
        *,
        chunk_size: int = 1000,
    ) -> int:
        """Delete stale rows for one corpus source and upsert the fresh clean rows."""
        with self.engine.begin() as conn:
            conn.execute(delete(lexical_corpus).where(lexical_corpus.c.source == source))
        return self.upsert_lexical_entries(entries, chunk_size=chunk_size)

    def upsert_corpus_source(self, receipt: dict[str, Any]) -> None:
        source = str(receipt.get("source") or "").strip()
        if not source:
            return
        row = {
            "source": source,
            "language": str(receipt.get("language") or ""),
            "url": str(receipt.get("url") or ""),
            "license": str(receipt.get("license") or ""),
            "dump_path": str(receipt.get("dump_path") or ""),
            "dump_bytes": int(receipt.get("dump_bytes") or 0),
            "raw_count": int(receipt.get("raw_count") or 0),
            "kept_count": int(receipt.get("kept_count") or 0),
            "synced_at": receipt.get("synced_at") or _utc_now(),
        }
        if self.dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as dialect_insert
        else:
            from sqlalchemy.dialects.sqlite import insert as dialect_insert

        with self.engine.begin() as conn:
            stmt = dialect_insert(corpus_sources).values([row])
            stmt = stmt.on_conflict_do_update(
                index_elements=["source"],
                set_={
                    "language": stmt.excluded.language,
                    "url": stmt.excluded.url,
                    "license": stmt.excluded.license,
                    "dump_path": stmt.excluded.dump_path,
                    "dump_bytes": stmt.excluded.dump_bytes,
                    "raw_count": stmt.excluded.raw_count,
                    "kept_count": stmt.excluded.kept_count,
                    "synced_at": stmt.excluded.synced_at,
                },
            )
            conn.execute(stmt)

    def list_corpus_sources(self) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = (
                conn.execute(select(corpus_sources).order_by(corpus_sources.c.source.asc()))
                .mappings()
                .all()
            )
            return [dict(r) for r in rows]

    def iter_lexical_corpus(
        self,
        *,
        languages: list[str] | None = None,
        fields: list[str] | None = None,
        sources: list[str] | None = None,
        include_coined: bool = True,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        stmt = select(lexical_corpus)
        if languages:
            stmt = stmt.where(lexical_corpus.c.language.in_([lang.lower() for lang in languages]))
        if fields:
            stmt = stmt.where(lexical_corpus.c.field.in_([f.lower() for f in fields]))
        if sources:
            stmt = stmt.where(lexical_corpus.c.source.in_(sources))
        if not include_coined:
            stmt = stmt.where(lexical_corpus.c.source != "coined")
        stmt = stmt.order_by(
            lexical_corpus.c.word.asc(),
            lexical_corpus.c.source.asc(),
            lexical_corpus.c.language.asc(),
        )
        if limit is not None:
            stmt = stmt.limit(limit)
        with self.engine.connect() as conn:
            return [dict(r) for r in conn.execute(stmt).mappings().all()]

    def lexical_corpus_summary(self) -> dict[str, Any]:
        with self.engine.connect() as conn:
            total = int(
                conn.execute(select(func.count()).select_from(lexical_corpus)).scalar() or 0
            )
            distinct_words = int(
                conn.execute(select(func.count(func.distinct(lexical_corpus.c.word)))).scalar() or 0
            )
            by_source = {
                str(s): int(c)
                for s, c in conn.execute(
                    select(lexical_corpus.c.source, func.count()).group_by(lexical_corpus.c.source)
                ).all()
            }
            by_language = {
                str(lang): int(c)
                for lang, c in conn.execute(
                    select(lexical_corpus.c.language, func.count()).group_by(
                        lexical_corpus.c.language
                    )
                ).all()
            }
            by_field = {
                str(f): int(c)
                for f, c in conn.execute(
                    select(lexical_corpus.c.field, func.count()).group_by(lexical_corpus.c.field)
                ).all()
            }
        return {
            "total_rows": total,
            "distinct_words": distinct_words,
            "by_source": by_source,
            "by_language": by_language,
            "by_field": by_field,
        }

    def upsert_stage_checkpoints(
        self,
        rows: list[dict[str, Any]],
        *,
        chunk_size: int = 500,
    ) -> int:
        if not rows:
            return 0
        now = _utc_now()
        deduped: dict[tuple[str, str, str], dict[str, Any]] = {}
        for item in rows:
            cand = str(item.get("candidate_name") or "").strip().lower()
            proj_id = str(item.get("project_id") or "")
            stage = str(item.get("stage_name") or "").strip().lower()
            if not cand or not stage:
                continue
            deduped[(cand, proj_id, stage)] = {
                "candidate_name": cand,
                "project_id": proj_id,
                "stage_name": stage,
                "stage_version": str(item.get("stage_version") or "v1"),
                "status": str(item.get("status") or "passed"),
                "payload_json": dict(item.get("payload_json") or {}),
                "computed_at": item.get("computed_at") or now,
                "expires_at": item.get("expires_at"),
                "invalidated_at": item.get("invalidated_at"),
                "invalidation_reason": str(item.get("invalidation_reason") or ""),
            }
        clean_rows = list(deduped.values())
        if not clean_rows:
            return 0

        if self.dialect == "postgresql":
            from sqlalchemy.dialects.postgresql import insert as dialect_insert
        else:
            from sqlalchemy.dialects.sqlite import insert as dialect_insert

        with self.engine.begin() as conn:
            for offset in range(0, len(clean_rows), chunk_size):
                batch = clean_rows[offset : offset + chunk_size]
                stmt = dialect_insert(stage_checkpoints).values(batch)
                stmt = stmt.on_conflict_do_update(
                    index_elements=["candidate_name", "project_id", "stage_name"],
                    set_={
                        "stage_version": stmt.excluded.stage_version,
                        "status": stmt.excluded.status,
                        "payload_json": stmt.excluded.payload_json,
                        "computed_at": stmt.excluded.computed_at,
                        "expires_at": stmt.excluded.expires_at,
                        "invalidated_at": stmt.excluded.invalidated_at,
                        "invalidation_reason": stmt.excluded.invalidation_reason,
                    },
                )
                conn.execute(stmt)
        return len(clean_rows)

    def get_stage_checkpoints(
        self,
        candidate_names: list[str],
        *,
        stage_names: list[str] | None = None,
        project_id: str = "",
    ) -> dict[tuple[str, str], dict[str, Any]]:
        if not candidate_names:
            return {}
        scopes = ["", project_id] if project_id else [""]
        found: dict[tuple[str, str], dict[str, Any]] = {}
        with self.engine.connect() as conn:
            for offset in range(0, len(candidate_names), 400):
                batch = candidate_names[offset : offset + 400]
                stmt = select(stage_checkpoints).where(
                    and_(
                        stage_checkpoints.c.candidate_name.in_(batch),
                        stage_checkpoints.c.project_id.in_(scopes),
                    )
                )
                if stage_names:
                    stmt = stmt.where(stage_checkpoints.c.stage_name.in_(stage_names))
                for row in conn.execute(stmt).mappings().all():
                    key = (str(row["candidate_name"]), str(row["stage_name"]))
                    # Project-specific row wins over global if both exist.
                    if key not in found or row["project_id"] == project_id:
                        found[key] = dict(row)
        return found

    def invalidate_stage_checkpoints(
        self,
        stage_name: str,
        *,
        project_id: str | None = None,
        candidate_names: list[str] | None = None,
        reason: str = "",
    ) -> int:
        now = _utc_now()
        conds = [stage_checkpoints.c.stage_name == stage_name]
        if project_id is not None:
            conds.append(stage_checkpoints.c.project_id == project_id)
        if candidate_names:
            conds.append(stage_checkpoints.c.candidate_name.in_(candidate_names))
        with self.engine.begin() as conn:
            res = conn.execute(
                update(stage_checkpoints)
                .where(and_(*conds))
                .values(
                    status="stale",
                    invalidated_at=now,
                    invalidation_reason=reason,
                )
            )
            return int(res.rowcount or 0)

    def stage_checkpoints_summary(
        self,
        expected_versions: dict[str, str],
        *,
        project_id: str | None = None,
    ) -> dict[str, dict[str, Any]]:
        now = _utc_now()
        stmt = select(stage_checkpoints)
        if project_id is not None:
            stmt = stmt.where(stage_checkpoints.c.project_id.in_(["", project_id]))
        summary: dict[str, dict[str, Any]] = {
            stage: {
                "current_version": ver,
                "total": 0,
                "valid": 0,
                "stale": 0,
                "version_mismatch": 0,
                "expired": 0,
                "failed": 0,
            }
            for stage, ver in expected_versions.items()
        }
        with self.engine.connect() as conn:
            for row in conn.execute(stmt).mappings().all():
                stage = str(row["stage_name"])
                bucket = summary.setdefault(
                    stage,
                    {
                        "current_version": expected_versions.get(stage, "v1"),
                        "total": 0,
                        "valid": 0,
                        "stale": 0,
                        "version_mismatch": 0,
                        "expired": 0,
                        "failed": 0,
                    },
                )
                bucket["total"] += 1
                status = str(row["status"])
                expected = expected_versions.get(stage)
                exp = row["expires_at"]
                if status == "stale" or row["invalidated_at"] is not None:
                    bucket["stale"] += 1
                elif expected is not None and str(row["stage_version"]) != expected:
                    bucket["version_mismatch"] += 1
                elif exp is not None and _as_utc(exp) <= now:
                    bucket["expired"] += 1
                else:
                    bucket["valid"] += 1
                    if status in ("failed", "error"):
                        bucket["failed"] += 1
        return summary
