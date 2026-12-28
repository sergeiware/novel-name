"""Tests for Stage 3 async verifiers, global TTL cache (AC3), and 429/5xx resilience (AC4)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from naming_engine.profiles import load_profile
from naming_engine.storage.adapter import StorageAdapter
from naming_engine.verifiers import (
    AsyncVerificationRunner,
    classify_candidate_outcome,
    get_verifier,
)
from naming_engine.verifiers.github import GitHubVerifier
from naming_engine.verifiers.homebrew import HomebrewVerifier


@pytest.mark.asyncio
async def test_homebrew_uses_xdg_cache_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    cache_dir = tmp_path / "novel-name"
    cache_dir.mkdir()
    (cache_dir / "homebrew-index.json").write_text(
        '{"formulae": ["takenbrew"], "casks": []}', encoding="utf-8"
    )

    async with httpx.AsyncClient(
        transport=httpx.MockTransport(lambda request: httpx.Response(503))
    ) as client:
        results = await get_verifier("homebrew").check_batch(
            ["takenbrew"], client, {"retry_base_delay": 0}
        )

    assert results[0].status == "taken"


@pytest.mark.asyncio
async def test_ttl_cache_prevents_outbound_requests_on_second_run(
    storage: StorageAdapter, tmp_path: Path
) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        url = str(request.url)
        if "formula.json" in url:
            return httpx.Response(200, json=[{"name": "takenbrew"}])
        if "cask.json" in url:
            return httpx.Response(200, json=[])
        if "crates.io" in url:
            if url.endswith("/takenpkg"):
                return httpx.Response(
                    200, json={"crate": {"downloads": 500, "max_version": "1.0.0"}}
                )
            return httpx.Response(404)
        if "pypi.org" in url or "npmjs.org" in url:
            return httpx.Response(404)
        if "api.github.com" in url:
            return httpx.Response(200, json={"total_count": 0, "items": []})
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    profile = load_profile("oss-package")
    hb = HomebrewVerifier(cache_dir=tmp_path / "hb_cache")
    gh = GitHubVerifier(auth_header="Bearer stub")
    runner = AsyncVerificationRunner(
        storage,
        profile,
        transport=transport,
        verifiers={"homebrew": hb, "github": gh},
    )

    first = await runner.verify_names(["cleanword", "takenpkg"])
    assert classify_candidate_outcome(first["cleanword"]) == "verified_clean"
    assert classify_candidate_outcome(first["takenpkg"]) == "eliminated_taken"
    assert "github" not in first["takenpkg"]
    assert "github" in first["cleanword"]
    first_call_count = len(calls)
    assert first_call_count > 0

    second = await runner.verify_names(["cleanword", "takenpkg"])
    assert len(calls) == first_call_count
    assert second["cleanword"]["crates"].from_cache is True
    assert second["cleanword"]["github"].from_cache is True


@pytest.mark.asyncio
async def test_rate_limit_and_5xx_backoff_records_error_without_aborting_batch(
    storage: StorageAdapter,
) -> None:
    attempts = {"flaky": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/simple/flaky/"):
            attempts["flaky"] += 1
            return httpx.Response(503, text="service unavailable")
        if url.endswith("/simple/good/"):
            return httpx.Response(404)
        return httpx.Response(404)

    profile = load_profile("oss-package", overrides={"verification": {"retry_base_delay": 0.01}})
    runner = AsyncVerificationRunner(storage, profile, transport=httpx.MockTransport(handler))
    res = await runner.verify_names(["flaky", "good"], surfaces_override=["pypi"])
    assert attempts["flaky"] == 4
    assert res["flaky"]["pypi"].status == "error"
    assert res["good"]["pypi"].status == "available"
    assert classify_candidate_outcome(res["flaky"]) == "verification_incomplete"
    assert classify_candidate_outcome(res["good"]) == "verified_clean"
    cached = storage.get_cached_collisions(["flaky", "good"], ["pypi"])
    assert ("flaky", "pypi") not in cached
    assert ("good", "pypi") in cached
    assert json.dumps(res["good"]["pypi"].evidence)


@pytest.mark.asyncio
async def test_pypi_simple_endpoint_catches_empty_reserved_projects() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url.endswith("/simple/emptyproj/"):
            return httpx.Response(200, json={"name": "emptyproj", "files": []})
        if url.endswith("/simple/freeproj/"):
            return httpx.Response(404)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        results = await get_verifier("pypi").check_batch(
            ["emptyproj", "freeproj"], client, {"retry_base_delay": 0}
        )

    by_name = {r.normalized_name: r for r in results}
    assert by_name["emptyproj"].status == "taken"
    assert by_name["emptyproj"].evidence.get("empty_project") is True
    assert by_name["freeproj"].status == "available"
