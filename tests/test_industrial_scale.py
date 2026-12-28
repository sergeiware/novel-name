"""Tests for industrial-scale PyPI /simple/ bulk index snapshot and LexiconMiner."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from naming_engine.generators.lexicon_miner import LexiconMiner
from naming_engine.profiles import load_profile
from naming_engine.verifiers.pypi import (
    PypiVerifier,
    default_pypi_cache_file,
    load_cached_pypi_index,
)


@pytest.mark.asyncio
async def test_pypi_bulk_index_caches_and_checks_without_per_name_calls(tmp_path: Path) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if str(request.url) == "https://pypi.org/simple/":
            return httpx.Response(
                200,
                json={
                    "projects": [
                        {"name": "Plasmon"},
                        {"name": "requests"},
                        {"name": "my_pkg"},
                    ]
                },
            )
        return httpx.Response(500)

    verifier = PypiVerifier(cache_dir=tmp_path)
    names = [
        "plasmon",
        "requests",
        "my-pkg",
        "freeone",
        "freetwo",
        "freethree",
        "freefour",
        "freefive",
        "freesix",
        "freeseven",
    ]
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        first = await verifier.check_batch(names, client, {"retry_base_delay": 0})
        second = await verifier.check_batch(names, client, {"retry_base_delay": 0})

    assert calls == ["https://pypi.org/simple/"]
    by_name = {r.normalized_name: r for r in first}
    assert by_name["plasmon"].status == "taken"
    assert by_name["requests"].status == "taken"
    assert by_name["my-pkg"].status == "taken"
    assert by_name["freeone"].status == "available"
    assert len(second) == len(names)
    cached = load_cached_pypi_index(tmp_path)
    assert cached is not None and "plasmon" in cached and "my-pkg" in cached


def test_lexicon_miner_yields_crisp_multidomain_homophone_free_nouns(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    cache_file = default_pypi_cache_file()
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_text("anvil\nbeacon\n", encoding="utf-8")

    profile = load_profile("oss-creative")
    seeds = list(LexiconMiner().generate({"seeds": ["chassis"]}, profile, budget=60))
    assert len(seeds) == 60
    names = {s.normalized_name for s in seeds}
    assert "anvil" not in names
    assert "beacon" not in names
    assert "feldene" not in names
    assert "mange" not in names
    assert "hickey" not in names
    assert not any(n.endswith(("ing", "ness", "hood", "ous")) for n in names)
    assert all(4 <= len(n) <= 8 for n in names)
    domains = {s.generation_meta.get("domain") for s in seeds}
    assert len(domains) >= 5
