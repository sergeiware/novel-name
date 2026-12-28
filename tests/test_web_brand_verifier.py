"""Tests for WebBrandVerifier and its integration in nn verify and nn check."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
from typer.testing import CliRunner

from naming_engine import adhoc
from naming_engine.cli import app
from naming_engine.models import CollisionResult
from naming_engine.profiles import load_profile
from naming_engine.storage.adapter import StorageAdapter
from naming_engine.verifiers import AsyncVerificationRunner, list_verifiers
from naming_engine.verifiers.web_brand import WebBrandVerifier


def _build_mock_transport(
    *,
    web_pages: dict[str, tuple[int, str]] | None = None,
    hf_orgs: dict[str, dict[str, Any]] | None = None,
    hf_models: dict[str, list[dict[str, Any]]] | None = None,
    hf_spaces: dict[str, list[dict[str, Any]]] | None = None,
    wikidata: dict[str, list[dict[str, Any]]] | None = None,
    fail_all: bool = False,
) -> httpx.MockTransport:
    pages = web_pages or {}
    orgs = hf_orgs or {}
    models = hf_models or {}
    spaces = hf_spaces or {}
    wd = wikidata or {}

    def handler(request: httpx.Request) -> httpx.Response:
        if fail_all:
            raise httpx.ConnectError("offline", request=request)

        host = (request.url.host or "").lower()
        path = request.url.path

        if host == "huggingface.co":
            if path.startswith("/api/organizations/") and path.endswith("/overview"):
                name = path.split("/")[3].lower()
                if name in orgs:
                    return httpx.Response(200, json=orgs[name], request=request)
                return httpx.Response(404, json={"error": "Not Found"}, request=request)
            if path == "/api/models":
                q = (request.url.params.get("search") or "").lower()
                return httpx.Response(200, json=models.get(q, []), request=request)
            if path == "/api/spaces":
                q = (request.url.params.get("search") or "").lower()
                return httpx.Response(200, json=spaces.get(q, []), request=request)
            return httpx.Response(404, request=request)

        if host == "www.wikidata.org":
            q = (request.url.params.get("search") or "").lower()
            return httpx.Response(200, json={"search": wd.get(q, [])}, request=request)

        if host in pages:
            status_code, html_body = pages[host]
            return httpx.Response(
                status_code,
                text=html_body,
                headers={"content-type": "text/html; charset=utf-8"},
                request=request,
            )

        raise httpx.ConnectError(f"NXDOMAIN {host}", request=request)

    return httpx.MockTransport(handler)


def test_web_brand_registered_in_verifiers_and_plugins_cli() -> None:
    assert "web_brand" in list_verifiers()
    runner = CliRunner()
    res = runner.invoke(app, ["plugins"], env={"NO_COLOR": "1", "TERM": "dumb"})
    assert res.exit_code == 0, res.output
    data = json.loads(res.output)
    assert "web_brand" in data["verifiers"]


def test_web_brand_verifier_fixed_word_set_classification_and_receipts() -> None:
    transport = _build_mock_transport(
        web_pages={
            "novai.ai": (
                200,
                "<html><head><title>Novai - AI Agent Platform</title>"
                '<meta name="description" content="Autonomous LLM workflow platform.">'
                "</head><body><h1>Novai</h1></body></html>",
            ),
            "parkedco.ai": (
                200,
                "<html><head><title>parkedco.ai - This domain is for sale</title></head>"
                "<body>Buy this domain on Dan.com</body></html>",
            ),
            "baker.io": (
                200,
                "<html><head><title>Baker Sourdough Club</title>"
                '<meta name="description" content="Artisan bread recipes and local meetups.">'
                "</head><body>Fresh loaves daily</body></html>",
            ),
            "cloudio.io": (
                200,
                "<html><head><title>Cloudio Developer Cloud</title>"
                '<meta name="description" content="Serverless API and SDK infrastructure.">'
                "</head><body>Deploy faster</body></html>",
            ),
        },
        hf_orgs={
            "hforg": {"name": "hforg", "fullname": "HF Org Labs", "numModels": 12, "numSpaces": 3}
        },
        hf_models={
            "bigmodel": [{"id": "labs/bigmodel", "downloads": 4200, "likes": 85}],
            "tinymodel": [{"id": "user/tinymodel", "downloads": 12, "likes": 1}],
        },
        hf_spaces={
            "coolspace": [{"id": "demo/coolspace", "likes": 90}],
        },
        wikidata={
            "wdkcorp": [
                {
                    "id": "Q12345",
                    "label": "WdkCorp",
                    "description": "American artificial intelligence software company",
                    "concepturi": "https://www.wikidata.org/entity/Q12345",
                }
            ]
        },
    )

    verifier = WebBrandVerifier(web_rate_per_sec=100.0, api_rate_per_sec=100.0, concurrency=8)
    fixed_words = [
        "novai",
        "parkedco",
        "baker",
        "cloudio",
        "hforg",
        "bigmodel",
        "tinymodel",
        "coolspace",
        "wdkcorp",
        "zylphora",
    ]

    async def _run() -> dict[str, CollisionResult]:
        async with httpx.AsyncClient(transport=transport) as client:
            out = await verifier.check_batch(fixed_words, client, {"retry_base_delay": 0.01})
        return {r.normalized_name: r for r in out}

    by_name = asyncio.run(_run())

    assert by_name["novai"].status == "taken"
    assert by_name["novai"].evidence["top_hit"]["source"] == "web:ai"
    assert by_name["parkedco"].status == "available"
    assert by_name["baker"].status == "soft_collision"
    assert by_name["baker"].evidence["top_hit"]["source"] == "web:io"
    assert by_name["cloudio"].status == "taken"
    assert by_name["hforg"].status == "taken"
    assert by_name["hforg"].evidence["top_hit"]["source"] == "huggingface:org"
    assert by_name["bigmodel"].status == "taken"
    assert by_name["bigmodel"].evidence["top_hit"]["source"] == "huggingface:models"
    assert by_name["tinymodel"].status == "soft_collision"
    assert by_name["coolspace"].status == "taken"
    assert by_name["coolspace"].evidence["top_hit"]["source"] == "huggingface:spaces"
    assert by_name["wdkcorp"].status == "taken"
    assert by_name["wdkcorp"].evidence["top_hit"]["source"] == "wikidata"

    clean = by_name["zylphora"]
    assert clean.status == "available"
    assert clean.evidence["grade"] == "clear"
    assert clean.evidence["checked_at"]
    assert set(clean.evidence["checked_sources"]) >= {
        "web:ai",
        "web:io",
        "web:dev",
        "huggingface:org",
        "huggingface:models",
        "huggingface:spaces",
        "wikidata",
    }


def test_web_brand_verifier_all_sources_offline_returns_error() -> None:
    transport = _build_mock_transport(fail_all=True)
    verifier = WebBrandVerifier(web_rate_per_sec=100.0, api_rate_per_sec=100.0, concurrency=4)

    async def _run() -> list[CollisionResult]:
        async with httpx.AsyncClient(transport=transport) as client:
            return await verifier.check_batch(["zylphora"], client, {"retry_base_delay": 0.001})

    res = asyncio.run(_run())[0]
    assert res.status == "error"
    assert res.evidence["grade"] == "error"
    assert res.evidence["errors"]


def test_tiered_runner_runs_web_brand_after_registries_and_caches(tmp_path: Any) -> None:
    store = StorageAdapter(f"sqlite:///{tmp_path / 'tier.db'}")
    store.init_db()
    profile = load_profile("oss-creative")

    tier_names = [t["name"] for t in profile.verification["tiers"]]
    assert tier_names == ["tier1_fast", "tier2_search", "tier3_web_brand"]

    seen_by_surface: dict[str, list[str]] = {
        "homebrew": [],
        "crates": [],
        "pypi": [],
        "github": [],
        "web_brand": [],
    }

    class _RecordingVerifier:
        default_ttl_days = 7

        def __init__(self, surface: str, taken_set: set[str]) -> None:
            self.surface = surface
            self._taken = taken_set

        async def check_batch(
            self,
            names: list[str],
            client: httpx.AsyncClient,
            config: dict[str, Any],
        ) -> list[CollisionResult]:
            seen_by_surface[self.surface].extend(names)
            return [
                CollisionResult(
                    n,
                    self.surface,
                    "taken" if n in self._taken else "available",
                    {"checked_sources": [self.surface], "grade": "clear"},
                )
                for n in names
            ]

    verifiers = {
        "homebrew": _RecordingVerifier("homebrew", set()),
        "crates": _RecordingVerifier("crates", set()),
        "pypi": _RecordingVerifier("pypi", {"pytaken"}),
        "github": _RecordingVerifier("github", {"ghtaken"}),
        "web_brand": _RecordingVerifier("web_brand", {"brandtaken"}),
    }

    runner = AsyncVerificationRunner(store, profile, verifiers=verifiers)
    fixed_words = ["pytaken", "ghtaken", "brandtaken", "zylphora"]
    first = asyncio.run(runner.verify_names(fixed_words))

    assert "web_brand" not in first["pytaken"]
    assert "web_brand" not in first["ghtaken"]
    assert first["brandtaken"]["web_brand"].status == "taken"
    assert first["zylphora"]["web_brand"].status == "available"
    assert seen_by_surface["web_brand"] == ["brandtaken", "zylphora"]

    # Second call should serve from SQLite TTL cache without calling web_brand again.
    second = asyncio.run(runner.verify_names(fixed_words))
    assert second["zylphora"]["web_brand"].from_cache is True
    assert seen_by_surface["web_brand"] == ["brandtaken", "zylphora"]


def test_cli_nn_check_includes_web_brand_gate_and_receipt(monkeypatch: Any) -> None:
    class _StubVerifier:
        default_ttl_days = 7

        def __init__(self, surface: str, mapping: dict[str, tuple[str, dict[str, Any]]]) -> None:
            self.surface = surface
            self._mapping = mapping

        async def check_batch(
            self,
            names: list[str],
            client: httpx.AsyncClient,
            config: dict[str, Any],
        ) -> list[CollisionResult]:
            return [
                CollisionResult(n, self.surface, *self._mapping.get(n, ("available", {})))
                for n in names
            ]

    overrides = {
        "pypi": _StubVerifier("pypi", {}),
        "crates": _StubVerifier("crates", {}),
        "homebrew": _StubVerifier("homebrew", {}),
        "github": _StubVerifier("github", {}),
        "web_brand": _StubVerifier(
            "web_brand",
            {
                "novai": (
                    "taken",
                    {
                        "grade": "strong_collision",
                        "checked_at": "2026-12-28T06:00:00+00:00",
                        "checked_sources": ["web:ai", "huggingface:org", "wikidata"],
                        "top_hit": {
                            "source": "web:ai",
                            "severity": "taken",
                            "title": "Novai AI",
                            "url": "https://novai.ai",
                            "detail": "Autonomous LLM workflow platform",
                        },
                    },
                ),
                "zylphora": (
                    "available",
                    {
                        "grade": "clear",
                        "checked_at": "2026-12-28T06:00:00+00:00",
                        "checked_sources": ["web:ai", "huggingface:org", "wikidata"],
                        "top_hit": None,
                    },
                ),
            },
        ),
    }

    real_fn = adhoc.check_names_adhoc

    def _patched(names: list[str], **kwargs: Any) -> dict[str, Any]:
        kwargs["verifier_overrides"] = overrides
        return real_fn(names, **kwargs)

    monkeypatch.setattr(adhoc, "check_names_adhoc", _patched)
    cli_runner = CliRunner()
    env = {"NO_COLOR": "1", "TERM": "dumb"}

    r_json = cli_runner.invoke(
        app,
        ["check", "novai", "zylphora", "--profile", "oss-creative", "--json"],
        env=env,
    )
    assert r_json.exit_code == 0, r_json.output
    data = json.loads(r_json.output)
    assert "web_brand" in data["surfaces_checked"]
    by_name = {row["normalized_name"]: row for row in data["results"]}

    assert by_name["novai"]["registry_gate_passed"] is False
    assert "brand_collision:web_brand" in by_name["novai"]["disqualify_reasons"]
    assert by_name["novai"]["top_web_brand"]["source"] == "web:ai"
    assert by_name["novai"]["top_web_brand"]["checked_at"] == "2026-12-28T06:00:00+00:00"

    assert by_name["zylphora"]["registry_gate_passed"] is True
    assert by_name["zylphora"]["surfaces"]["web_brand"] == "available"
    assert by_name["zylphora"]["top_web_brand"]["checked_sources"] == [
        "web:ai",
        "huggingface:org",
        "wikidata",
    ]

    r_table = cli_runner.invoke(
        app,
        ["check", "novai", "zylphora", "--profile", "oss-creative"],
        env=env,
    )
    assert r_table.exit_code == 0, r_table.output
    assert "WEB BRAND" in r_table.output
    assert "Novai AI" in r_table.output
