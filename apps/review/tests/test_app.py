from __future__ import annotations

import asyncio
from threading import Event
from unittest.mock import patch

import httpx
import pytest
from conftest import HEADERS
from review_app.server import create_app
from tailnet_app_kit import contract
from tailnet_app_kit.member import assert_member_headers

from naming_engine.models import CandidateSeed


@pytest.mark.tailnet_app_kit_clause("WA-3", "WA-5", "WA-18")
async def test_page_assets_deep_link_and_member_headers(client, app):
    checked = await asyncio.to_thread(assert_member_headers, app, headers=HEADERS)
    assert "/api/events 200" in checked
    page = await client.get("/")
    assert page.status_code == 200
    assert 'class="tab active" data-view="list"' in page.text
    assert 'id="btnUndo"' in page.text
    assert "btnRefreshRanking" not in page.text
    assert "<style" not in page.text
    assert 'src="/novel-name/assets/' in page.text
    assert (await client.get("/review")).text == page.text
    assert (await client.get("/novel-name/")).status_code == 404
    for path in ("/favicon.svg", "/favicon.ico", "/apple-touch-icon.png", "/manifest.webmanifest"):
        response = await client.get(path)
        assert response.status_code == 200
        for key, value in contract.SECURITY_HEADERS.items():
            assert response.headers[key] == value
    assert (await client.get("/manifest.webmanifest")).json()["short_name"] == "novel-name"
    assert (await client.get("/apple-touch-icon.png")).content.startswith(b"\x89PNG\r\n\x1a\n")
    for marker in contract.OLD_SHELL_MARKERS:
        assert marker not in page.text


@pytest.mark.parametrize(
    "action,verdict",
    [("yes", "liked"), ("maybe", "shortlisted"), ("no", "rejected"), ("lock", "locked")],
)
async def test_verdict_notes_tags_history_candidates_and_undo(client, action, verdict):
    initial = (await client.get("/api/state")).json()["data"]
    assert {p["slug"] for p in initial["projects"]} == {"demo", "empty"}
    ranked = initial["reviews"]["demo"]["ranked"]
    assert len(ranked["queue"]) == 4
    name = ranked["queue"][0]["name"]
    assert (await client.get("/api/answer")).json() == {"authorized": True}
    response = await client.post(
        "/api/answer",
        json={
            "project": "demo",
            "name": name,
            "action": action,
            "reason_tags": ["too_long"],
            "feedback_note": "A useful note",
        },
    )
    assert response.status_code == 200
    answer = response.json()
    assert answer["recorded"]["verdict"] == verdict
    assert answer["recorded"]["reason_tags"] == ["too_long"]
    assert answer["recorded"]["feedback_note"] == "A useful note"
    assert name not in [item["name"] for item in answer["queue"]]
    assert answer["stats"]["waiting_count"] == 3
    saved = (await client.get("/api/state")).json()["data"]["reviews"]["demo"]
    assert saved["history"][0]["name"] == name
    assert saved["history"][0]["feedback_note"] == "A useful note"
    assert any(c["name"] == name for c in saved["candidates"]) == (action != "no")
    assert (await client.get("/api/undo")).json() == {"authorized": True}
    undo = await client.post(
        "/api/undo",
        json={
            "project": "demo",
            "review_id": answer["recorded"]["id"],
            "name": name,
            "restore_stage_status": "verified_clean",
        },
    )
    assert undo.status_code == 200
    assert undo.json()["undone"]["restored_stage_status"] == "verified_clean"
    assert undo.json()["stats"]["waiting_count"] == 4
    assert any(item["name"] == name for item in undo.json()["queue"])
    assert (await client.get("/api/state")).json()["data"]["reviews"]["demo"]["history"] == []


@pytest.mark.parametrize("path", ["/api/answer", "/api/undo", "/unknown"])
@pytest.mark.parametrize(
    "headers",
    [
        {},
        {"Origin": "http://testserver"},
        {"Tailscale-User-Login": "outsider@example.invalid", "Origin": "http://testserver"},
        {"Tailscale-User-Login": "reviewer@example.invalid"},
        {**HEADERS, "Origin": "https://testserver"},
        {**HEADERS, "Origin": "http://testserver:444"},
        {**HEADERS, "Origin": "https://foreign.invalid", "Sec-Fetch-Site": "same-origin"},
        {**HEADERS, "Host": "foreign.invalid"},
    ],
)
async def test_refuses_before_reading_body(app, path, headers):
    async def unreadable_body():
        raise AssertionError("unauthorized request body was read")
        yield b"{"

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        response = await client.post(path, headers=headers, content=unreadable_body())
    assert response.status_code == 403
    for key, value in contract.SECURITY_HEADERS.items():
        assert response.headers[key] == value


@pytest.mark.tailnet_app_kit_clause("WA-3")
async def test_fail_closed_empty_lists_and_unknown_identity(store, monkeypatch):
    for variable in (
        "NOVEL_NAME_REVIEW_USERS",
        "NOVEL_NAME_REVIEW_ORIGINS",
        "TAILNET_APP_ALLOWED_HOSTS",
    ):
        with monkeypatch.context() as context:
            context.setenv(variable, "")
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=create_app(store)), base_url="http://testserver"
            ) as client:
                assert (
                    await client.post("/api/answer", headers=HEADERS, content=b"{")
                ).status_code == 403
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(store)), base_url="http://testserver"
    ) as client:
        for headers in ({}, {"Tailscale-User-Login": "outsider@example.invalid"}):
            assert (await client.get("/", headers=headers)).status_code == 200
            for path in ("/api/answer", "/api/undo"):
                refused = await client.get(path, headers={**headers, "Origin": "http://testserver"})
                assert refused.status_code == 403
                refused = await client.post(
                    path, headers={**headers, "Origin": "http://testserver"}, content=b"{"
                )
                assert refused.status_code == 403


async def test_config_file_and_environment_precedence(store, monkeypatch, tmp_path):
    config = tmp_path / "access.toml"
    config.write_text(
        'allowed_users = ["reviewer@example.invalid"]\n'
        'allowed_hosts = ["testserver"]\n'
        'allowed_origins = ["http://testserver"]\n'
    )
    monkeypatch.setenv("NOVEL_NAME_REVIEW_CONFIG", str(config))
    for variable in (
        "NOVEL_NAME_REVIEW_USERS",
        "NOVEL_NAME_REVIEW_ORIGINS",
        "TAILNET_APP_ALLOWED_HOSTS",
    ):
        monkeypatch.delenv(variable)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(store)), base_url="http://testserver"
    ) as client:
        assert (await client.get("/api/answer", headers=HEADERS)).status_code == 200
    monkeypatch.setenv("NOVEL_NAME_REVIEW_USERS", "")
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(store)), base_url="http://testserver"
    ) as client:
        assert (await client.get("/api/answer", headers=HEADERS)).status_code == 403


@pytest.mark.parametrize(
    "body", [b"{", b"[]", b"{}", b'{"project":"demo","name":"x","action":"bad"}', b"x" * 65537]
)
async def test_invalid_authorized_body_does_not_mutate(client, body):
    response = await client.post("/api/answer", content=body)
    assert response.status_code in {400, 413}
    assert (await client.get("/api/state")).json()["data"]["reviews"]["demo"]["history"] == []


@pytest.mark.tailnet_app_kit_clause("WA-6")
async def test_health_public_and_dependency_failure(client, store):
    response = await client.get("/healthz", headers={"Tailscale-User-Login": ""})
    assert response.json() == {"app": "novel-name", "revision": "test-revision", "status": "ok"}
    with patch("review_app.server.NullPool.connect", side_effect=OSError("unavailable")):
        response = await client.get("/healthz", headers={"Tailscale-User-Login": ""})
    assert response.status_code == 503
    assert response.json()["status"] == "degraded"
    assert response.json()["down"] == ["database"]


@pytest.mark.tailnet_app_kit_clause("WA-15")
async def test_shared_cache_and_filtered_names(client, store):
    project = store.get_project("demo")
    store.upsert_candidates(
        project["id"],
        [(CandidateSeed(name="mira", generator_name="demo"), 0.9)],
        stage_status="filtered",
    )
    candidate = next(c for c in store.list_candidates(project["id"]) if c["name"] == "mira")
    store.record_evaluation(
        candidate["id"],
        model_id="meaning-judge-v1",
        composite_score=85,
        rubric_scores={"meaning_fit": 85, "passed": True},
        rationale="A concise project name.",
    )
    with patch.object(store, "list_projects", wraps=store.list_projects) as reads:
        responses = await asyncio.gather(*(client.get("/api/state") for _ in range(10)))
    assert reads.call_count == 1
    assert all(r.status_code == 200 for r in responses)
    assert len({r.json()["version"] for r in responses}) == 1
    data = responses[0].json()["data"]["reviews"]["demo"]
    assert "mira" not in [x["name"] for x in data["ranked"]["queue"]]
    assert "mira" in [x["name"] for x in data["filtered"]["queue"]]


async def test_a_verdict_does_not_wait_for_the_full_read(client, store):
    released = Event()
    listed = store.list_projects

    def slow(*args, **kwargs):
        released.wait(5)
        return listed(*args, **kwargs)

    await client.get("/api/state")
    with patch.object(store, "list_projects", side_effect=slow):
        answer = asyncio.create_task(
            client.post("/api/answer", json={"project": "demo", "name": "kestrel", "action": "yes"})
        )
        done, _ = await asyncio.wait({answer}, timeout=3)
        released.set()
        assert done and answer.result().status_code == 200
        state = (await client.get("/api/state")).json()["data"]["reviews"]["demo"]
    assert state["history"][0]["name"] == "kestrel"


async def test_openapi_inventories_all_writes(client):
    schema = (await client.get("/openapi.json")).json()
    writes = {
        (m.upper(), p)
        for p, operations in schema["paths"].items()
        for m in operations
        if m.upper() in {"POST", "PUT", "PATCH", "DELETE"}
    }
    assert writes == {("POST", "/api/answer"), ("POST", "/api/undo")}
