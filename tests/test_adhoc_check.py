"""Tests for fast configurable ad-hoc word/batch validation (nn check + MCP tool)."""

from __future__ import annotations

import json
from typing import Any

import httpx
from typer.testing import CliRunner

from naming_engine import adhoc
from naming_engine.cli import app
from naming_engine.mcp_server import TOOLS, handle_rpc_message
from naming_engine.models import CollisionResult
from naming_engine.storage.adapter import StorageAdapter


class _FakeVerifier:
    def __init__(self, surface: str, responses: dict[str, tuple[str, dict[str, Any]]]) -> None:
        self.surface = surface
        self.default_ttl_days = 7
        self._responses = responses

    async def check_batch(
        self,
        names: list[str],
        client: httpx.AsyncClient,
        config: dict[str, Any],
    ) -> list[CollisionResult]:
        out: list[CollisionResult] = []
        for n in names:
            status, evidence = self._responses.get(n, ("available", {}))
            out.append(CollisionResult(n, self.surface, status, evidence))
        return out


def _fake_overrides() -> dict[str, Any]:
    return {
        "pypi": _FakeVerifier("pypi", {"atrium": ("taken", {}), "plasmon": ("available", {})}),
        "crates": _FakeVerifier("crates", {"atrium": ("taken", {}), "plasmon": ("available", {})}),
        "npm": _FakeVerifier("npm", {"atrium": ("taken", {}), "plasmon": ("available", {})}),
        "github": _FakeVerifier(
            "github",
            {
                "plasmon": (
                    "available",
                    {
                        "grade": "negligible_collision",
                        "exact_hits": [
                            {
                                "full_name": "example/plasmon",
                                "stars": 12,
                                "pushed_at": "2015-10-08",
                                "description": "Old demo client",
                            }
                        ],
                    },
                ),
                "atrium": ("taken", {"grade": "strong_collision", "exact_hits": []}),
            },
        ),
    }


def test_check_names_adhoc_enforces_hard_gate_and_github_description() -> None:
    res = adhoc.check_names_adhoc(
        ["plasmon", "atrium"],
        profile="oss-creative",
        surfaces=["pypi", "crates", "github"],
        verifier_overrides=_fake_overrides(),
    )
    assert res["profile"] == "oss-creative"
    assert res["required_surfaces"] == ["pypi", "crates"]
    by_name = {r["normalized_name"]: r for r in res["results"]}
    assert by_name["plasmon"]["registry_gate_passed"] is True
    assert by_name["plasmon"]["top_github"]["full_name"] == "example/plasmon"
    assert by_name["plasmon"]["top_github"]["description"] == "Old demo client"
    assert by_name["atrium"]["registry_gate_passed"] is False
    assert by_name["atrium"]["disqualify_reasons"]


def test_cli_nn_check_json_and_table(monkeypatch: Any) -> None:
    overrides = _fake_overrides()
    real_fn = adhoc.check_names_adhoc

    def _patched(names: list[str], **kwargs: Any) -> dict[str, Any]:
        kwargs["verifier_overrides"] = overrides
        return real_fn(names, **kwargs)

    monkeypatch.setattr(adhoc, "check_names_adhoc", _patched)
    runner = CliRunner()
    env = {"NO_COLOR": "1", "TERM": "dumb"}

    r_json = runner.invoke(
        app,
        [
            "check",
            "plasmon",
            "atrium",
            "--profile",
            "oss-creative",
            "--surfaces",
            "pypi,crates,github",
            "--json",
        ],
        env=env,
    )
    assert r_json.exit_code == 0, r_json.output
    data = json.loads(r_json.output)
    assert len(data["results"]) == 2
    assert data["results"][0]["registry_gate_passed"] is True
    assert data["results"][1]["registry_gate_passed"] is False

    r_table = runner.invoke(
        app,
        ["check", "plasmon", "--profile", "oss-creative", "--surfaces", "pypi,crates,github"],
        env=env,
    )
    assert r_table.exit_code == 0, r_table.output
    assert "plasmon" in r_table.output
    assert "Old demo client" in r_table.output


def test_mcp_naming_check_names_registered_and_callable(monkeypatch: Any, tmp_path: Any) -> None:
    tool_names = {t["name"] for t in TOOLS}
    assert "naming_check_names" in tool_names

    overrides = _fake_overrides()
    real_fn = adhoc.check_names_adhoc

    def _patched(names: list[str], **kwargs: Any) -> dict[str, Any]:
        kwargs["verifier_overrides"] = overrides
        return real_fn(names, **kwargs)

    monkeypatch.setattr(adhoc, "check_names_adhoc", _patched)
    store = StorageAdapter(f"sqlite:///{tmp_path / 'test.db'}")
    store.init_db()
    resp = handle_rpc_message(
        store,
        {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "naming_check_names",
                "arguments": {
                    "names": ["plasmon"],
                    "profile": "oss-creative",
                    "surfaces": ["pypi", "crates", "github"],
                },
            },
        },
    )
    assert resp is not None
    payload = json.loads(resp["result"]["content"][0]["text"])
    assert payload["results"][0]["registry_gate_passed"] is True


def test_crude_rhyme_science_term_and_suite_separation() -> None:
    res = adhoc.check_names_adhoc(
        ["plasmon", "tectum", "thallus"],
        profile="oss-creative",
        surfaces=["pypi", "crates"],
        suite_anchors=["tecton", "togi", "flok"],
        verifier_overrides=_fake_overrides(),
    )
    by_name = {r["normalized_name"]: r for r in res["results"]}
    assert by_name["plasmon"]["quality_passed"] is True
    assert by_name["plasmon"]["quality_score"] >= 0.85
    assert by_name["tectum"]["quality_passed"] is False
    assert "crude_rhyme" in by_name["tectum"]["quality_flags"]
    assert "too_close_to_suite" in by_name["tectum"]["quality_flags"]
    assert by_name["thallus"]["quality_passed"] is False
    assert "crude_rhyme" in by_name["thallus"]["quality_flags"]
