"""Tests for modular stage-versioned caching and selective stage invalidation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
from typer.testing import CliRunner

from naming_engine import stage_cache, sweep
from naming_engine.cli import app
from naming_engine.dictation import DictationResult
from naming_engine.models import CollisionResult
from naming_engine.storage.adapter import StorageAdapter


class _CountingVerifier:
    default_ttl_days = 7

    def __init__(self, surface: str) -> None:
        self.surface = surface
        self.calls: list[list[str]] = []

    async def check_batch(
        self,
        names: list[str],
        client: httpx.AsyncClient,
        config: dict[str, Any],
    ) -> list[CollisionResult]:
        self.calls.append(list(names))
        return [
            CollisionResult(n, self.surface, "available", {"grade": "clear"})
            for n in names
        ]


def _make_counting_dictation(counter: list[list[str]]):
    def _run(names: list[str], settings: dict[str, Any]) -> list[DictationResult]:
        counter.append(list(names))
        return [
            DictationResult(
                name=n,
                status="passed",
                heard=8,
                total=8,
                pass_share=0.75,
                engine="stub",
            )
            for n in names
        ]

    return _run


def test_sweep_checkpoints_selective_invalidation_and_zero_rework_recompute(
    tmp_path: Path,
) -> None:
    store = StorageAdapter(f"sqlite:///{tmp_path / 'stage.db'}")
    store.init_db()
    store.create_project(
        "demo",
        "oss-creative",
        {"description": "modular structural lattice", "seeds": ["lattice", "stratum"]},
    )

    verifiers = {
        "homebrew": _CountingVerifier("homebrew"),
        "crates": _CountingVerifier("crates"),
        "pypi": _CountingVerifier("pypi"),
        "github": _CountingVerifier("github"),
        "web_brand": _CountingVerifier("web_brand"),
    }
    dictation_calls: list[list[str]] = []

    res = sweep.run_industrial_sweep(
        store,
        "demo",
        words_override=["lumen", "forza"],
        cache_dir=tmp_path / "empty-cache",
        sync_indexes=False,
        include_coined=False,
        min_embedding_score=0.0,
        owned_names_override=[],
        frequency_ranks_override={"lumen": 5000, "forza": 5000},
        verifiers_override=verifiers,
        dictation_fn=_make_counting_dictation(dictation_calls),
    )
    assert res["local_survivors"] == 2
    assert len(verifiers["pypi"].calls) == 1
    assert len(verifiers["github"].calls) == 1
    assert len(verifiers["web_brand"].calls) == 1
    assert len(dictation_calls) == 1

    # Verify all 7 stages have valid checkpoints.
    st_before = stage_cache.stages_status(store, project_slug="demo")
    for stage in stage_cache.STAGE_NAMES:
        assert st_before["stages"][stage]["valid"] >= 2, f"missing valid checkpoint for {stage}"
        assert st_before["stages"][stage]["stale"] == 0

    # Selectively invalidate ONLY dictation.
    inv = stage_cache.invalidate_stage(
        store, "dictation", project_slug="demo", reason="new_whisper_model"
    )
    assert inv["stage"] == "dictation"
    assert inv["invalidated_count"] == 2

    st_after_inv = stage_cache.stages_status(store, project_slug="demo")
    assert st_after_inv["stages"]["dictation"]["stale"] == 2
    assert st_after_inv["stages"]["dictation"]["valid"] == 0
    # All other stages remain completely valid.
    assert st_after_inv["stages"]["registry_tier1"]["valid"] == 2
    assert st_after_inv["stages"]["registry_tier2"]["valid"] == 2
    assert st_after_inv["stages"]["web_brand"]["valid"] == 2
    assert st_after_inv["stages"]["meaning_fit"]["valid"] == 2

    # Recompute stale stages: ONLY dictation runs; 0 calls to PyPI/crates/GitHub/web_brand!
    recomp = stage_cache.recompute_stale_stages(
        store,
        "demo",
        verifiers_override=verifiers,
        dictation_fn=_make_counting_dictation(dictation_calls),
    )
    assert recomp["recomputed_by_stage"]["dictation"] == 2
    assert recomp["recomputed_by_stage"]["registry_tier1"] == 0
    assert recomp["recomputed_by_stage"]["registry_tier2"] == 0
    assert recomp["recomputed_by_stage"]["web_brand"] == 0
    assert recomp["reused_by_stage"]["registry_tier1"] == 2
    assert recomp["reused_by_stage"]["registry_tier2"] == 2
    assert recomp["reused_by_stage"]["web_brand"] == 2
    assert len(dictation_calls) == 2
    assert len(verifiers["pypi"].calls) == 1
    assert len(verifiers["github"].calls) == 1
    assert len(verifiers["web_brand"].calls) == 1


def test_automatic_version_bump_invalidates_only_bumped_stage(tmp_path: Path) -> None:
    store = StorageAdapter(f"sqlite:///{tmp_path / 'ver.db'}")
    store.init_db()
    store.create_project("demo", "oss-creative", {"description": "lattice"})

    verifiers = {
        "homebrew": _CountingVerifier("homebrew"),
        "crates": _CountingVerifier("crates"),
        "pypi": _CountingVerifier("pypi"),
        "github": _CountingVerifier("github"),
        "web_brand": _CountingVerifier("web_brand"),
    }
    dictation_calls: list[list[str]] = []

    sweep.run_industrial_sweep(
        store,
        "demo",
        words_override=["lumen"],
        cache_dir=tmp_path / "empty-cache",
        sync_indexes=False,
        include_coined=False,
        min_embedding_score=0.0,
        owned_names_override=[],
        frequency_ranks_override={"lumen": 5000},
        verifiers_override=verifiers,
        dictation_fn=_make_counting_dictation(dictation_calls),
    )
    assert len(verifiers["web_brand"].calls) == 1
    assert len(verifiers["pypi"].calls) == 1

    # Bump web_brand schema version to v2 -> ONLY web_brand mismatches and recomputes.
    status_v2 = stage_cache.stages_status(
        store, project_slug="demo", version_overrides={"web_brand": "v2"}
    )
    assert status_v2["stages"]["web_brand"]["version_mismatch"] == 1
    assert status_v2["stages"]["registry_tier1"]["valid"] == 1

    recomp = stage_cache.recompute_stale_stages(
        store,
        "demo",
        verifiers_override=verifiers,
        dictation_fn=_make_counting_dictation(dictation_calls),
        version_overrides={"web_brand": "v2"},
    )
    assert recomp["recomputed_by_stage"]["web_brand"] == 1
    assert recomp["recomputed_by_stage"]["registry_tier1"] == 0
    assert recomp["recomputed_by_stage"]["dictation"] == 0
    assert len(verifiers["web_brand"].calls) == 2
    assert len(verifiers["pypi"].calls) == 1
    assert len(dictation_calls) == 1


def test_cli_invalidate_stages_status_and_recompute_stale(tmp_path: Path) -> None:
    db_url = f"sqlite:///{tmp_path / 'cli_stage.db'}"
    store = StorageAdapter(db_url)
    store.init_db()
    proj = store.create_project("demo", "oss-creative", {"description": "lattice"})
    store.upsert_stage_checkpoints(
        [
            stage_cache.make_checkpoint_row(
                "lumen",
                "dictation",
                project_id=proj["id"],
                stage_version=stage_cache.default_stage_versions()["dictation"],
                status="passed",
                payload={"heard": 8, "total": 8},
            ),
            stage_cache.make_checkpoint_row(
                "lumen",
                "web_brand",
                project_id="",
                stage_version=stage_cache.default_stage_versions()["web_brand"],
                status="passed",
                payload={"status": "available"},
            ),
        ]
    )

    runner = CliRunner()
    env = {"NO_COLOR": "1", "TERM": "dumb"}

    r_inv = runner.invoke(
        app,
        [
            "invalidate",
            "--stage",
            "dictation",
            "--project",
            "demo",
            "--reason",
            "model_upgrade",
            "--db",
            db_url,
            "--json",
        ],
        env=env,
    )
    assert r_inv.exit_code == 0, r_inv.output
    inv_data = json.loads(r_inv.output)
    assert inv_data["stage"] == "dictation"
    assert inv_data["invalidated_count"] == 1

    r_stat = runner.invoke(
        app,
        ["stages-status", "--project", "demo", "--db", db_url],
        env=env,
    )
    assert r_stat.exit_code == 0, r_stat.output
    assert "dictation" in r_stat.output
    assert "stale=1" in r_stat.output
    assert "web_brand" in r_stat.output
