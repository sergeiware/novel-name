"""Tests for plugin registries, extra domain profiles, RDAP+DNS verifier, and MCP server."""

from __future__ import annotations

import json

import httpx
import pytest

from naming_engine.generators import list_generators, register_generator
from naming_engine.mcp_server import handle_rpc_message
from naming_engine.models import CandidateSeed
from naming_engine.profiles import available_profiles, load_profile
from naming_engine.storage.adapter import StorageAdapter
from naming_engine.verifiers import AsyncVerificationRunner, list_verifiers
from naming_engine.verifiers.rdap_dns import RdapDnsVerifier


def test_builtin_plugins_and_all_four_domain_profiles() -> None:
    profiles = available_profiles()
    for expected in ("oss-package", "startup-company", "product-feature", "book-creative"):
        assert expected in profiles
        loaded = load_profile(expected)
        assert loaded.name == expected
    assert "datamuse_expander" in list_generators()
    assert "domain_com" in list_verifiers()


def test_runtime_plugin_registration() -> None:
    class DummyGen:
        name = "dummy_test_gen"

        def generate(self, brief, profile, budget):
            yield CandidateSeed(name="dummyword", generator_name=self.name)

    register_generator(DummyGen())
    assert "dummy_test_gen" in list_generators()


@pytest.mark.asyncio
async def test_rdap_verifier_classifies_404_available_and_200_taken(
    storage: StorageAdapter,
) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "takenbrand.com" in str(request.url):
            return httpx.Response(200, json={"ldhName": "takenbrand.com"})
        return httpx.Response(404)

    profile = load_profile("startup-company")
    runner = AsyncVerificationRunner(
        storage,
        profile,
        transport=httpx.MockTransport(handler),
        verifiers={"domain_com": RdapDnsVerifier("com")},
    )
    res = await runner.verify_names(["takenbrand", "openbrand"], surfaces_override=["domain_com"])
    assert res["takenbrand"]["domain_com"].status == "taken"
    assert res["openbrand"]["domain_com"].status == "available"


def test_mcp_server_initialize_list_and_review_roundtrip(storage: StorageAdapter) -> None:
    storage.create_project("demo", "oss-package", {"seeds": ["relay"]})

    init_resp = handle_rpc_message(storage, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "novel-name"

    list_resp = handle_rpc_message(storage, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert list_resp is not None
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert {
        "naming_list_projects",
        "naming_generate",
        "naming_verify",
        "naming_get_survivors",
        "naming_record_review",
        "naming_get_taste_context",
    } <= tool_names

    rev_resp = handle_rpc_message(
        storage,
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {
                "name": "naming_record_review",
                "arguments": {
                    "project": "demo",
                    "name": "relayo",
                    "verdict": "liked",
                    "reason_tags": ["punchy"],
                    "note": "nice rhythm",
                },
            },
        },
    )
    assert rev_resp is not None
    assert rev_resp["result"]["isError"] is False
    body = json.loads(rev_resp["result"]["content"][0]["text"])
    assert body["review"]["verdict"] == "liked"
