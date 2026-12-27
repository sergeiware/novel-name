"""Tests for Alembic migrations, SQLite StorageAdapter, TTL cache, and review memory."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import Connection, Engine, inspect
from sqlalchemy.dialects import postgresql

from naming_engine.models import CandidateSeed, CollisionResult
from naming_engine.storage.adapter import StorageAdapter


@pytest.mark.parametrize("schema_exists", [True, False])
def test_init_db_only_creates_a_missing_postgres_schema(monkeypatch, schema_exists: bool) -> None:
    # Exercise the adapter directly to check DDL at the PostgreSQL boundary without a server.
    engine = MagicMock(spec=Engine)
    engine.execution_options.return_value = engine
    conn = MagicMock(spec=Connection)
    engine.begin.return_value.__enter__.return_value = conn
    conn.execute.return_value.scalar.return_value = 1 if schema_exists else None
    monkeypatch.setattr("naming_engine.storage.adapter.create_engine", lambda *a, **kw: engine)
    create_all = MagicMock()
    monkeypatch.setattr("naming_engine.storage.adapter.metadata.create_all", create_all)

    store = StorageAdapter("postgresql://localhost/names", schema='review"team')
    store.init_db()

    lookup, *ddl = conn.execute.call_args_list
    assert str(lookup.args[0]) == (
        "SELECT 1 FROM information_schema.schemata WHERE schema_name = :schema"
    )
    assert lookup.args[1] == {"schema": 'review"team'}
    if schema_exists:
        assert ddl == []
    else:
        (create_schema,) = ddl
        assert str(create_schema.args[0].compile(dialect=postgresql.dialect())).strip() == (
            'CREATE SCHEMA IF NOT EXISTS "review""team"'
        )
    create_all.assert_called_once_with(store.engine)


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
