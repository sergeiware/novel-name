"""Tests for Alembic migrations, SQLite StorageAdapter, TTL cache, and review memory."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import inspect

from naming_engine.models import CandidateSeed, CollisionResult
from naming_engine.storage.adapter import StorageAdapter


def test_alembic_upgrade_creates_all_tables(tmp_path: Path, monkeypatch) -> None:
    db_file = tmp_path / "alembic_test.db"
    db_url = f"sqlite:///{db_file}"
    monkeypatch.setenv("NAMING_DB_URL", db_url)
    repo_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(repo_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(repo_root / "migrations"))
    cfg.set_main_option("sqlalchemy.url", db_url)
    command.upgrade(cfg, "head")

    adapter = StorageAdapter(db_url=db_url)
    tables = set(inspect(adapter.engine).get_table_names())
    assert {
        "projects",
        "generation_runs",
        "candidates",
        "collision_cache",
        "agent_evaluations",
        "human_reviews",
        "taste_rules",
        "candidate_rankings",
        "dictation_checks",
    }.issubset(tables)


def test_collision_cache_respects_ttl(storage: StorageAdapter) -> None:
    now = datetime.now(UTC)
    fresh = CollisionResult(
        normalized_name="freshpkg",
        surface="pypi",
        status="available",
        evidence={"http_status": 404},
        checked_at=now,
        expires_at=now + timedelta(days=14),
    )
    expired = CollisionResult(
        normalized_name="stalekg",
        surface="pypi",
        status="taken",
        evidence={"http_status": 200},
        checked_at=now - timedelta(days=20),
        expires_at=now - timedelta(days=1),
    )
    storage.put_cached_collisions([fresh, expired])
    hits = storage.get_cached_collisions(["freshpkg", "stalekg"], ["pypi"], now=now)
    assert ("freshpkg", "pypi") in hits
    assert hits[("freshpkg", "pypi")].from_cache is True
    assert ("stalekg", "pypi") not in hits


def test_review_verdicts_persist_and_filter_survivors(storage: StorageAdapter) -> None:
    proj = storage.create_project("demo", "oss-package", {"seeds": ["relay"]})
    storage.upsert_candidates(
        proj["id"],
        [
            (CandidateSeed("alpha", "phonetic_synth"), 0.9),
            (CandidateSeed("beta", "phonetic_synth"), 0.8),
            (CandidateSeed("gamma", "phonetic_synth"), 0.7),
        ],
        stage_status="verified_clean",
    )
    storage.record_review(
        proj["id"], "alpha", "rejected", reason_tags=["too_generic"], feedback_note="bland"
    )
    storage.record_review(proj["id"], "beta", "batch_skipped", batch_id="batch-1")

    default_survivors = [s["name"] for s in storage.get_survivors(proj["id"])]
    assert default_survivors == ["gamma"]

    with_skipped = [s["name"] for s in storage.get_survivors(proj["id"], include_skipped=True)]
    assert set(with_skipped) == {"beta", "gamma"}
