from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest
import wn
from review_app.server import create_app, demo_store
from tailnet_app_kit import contract

ROOT = Path(__file__).resolve().parents[1]
HEADERS = {"Tailscale-User-Login": "reviewer@example.invalid", "Origin": "http://testserver"}


@pytest.fixture(scope="session", autouse=True)
def wordnet(tmp_path_factory):
    wn.config.data_directory = tmp_path_factory.mktemp("wn")
    wn.add(ROOT.parents[1] / "tests/data/oewn-subset.xml.gz", progress_handler=None)


@pytest.fixture(autouse=True)
def environment(monkeypatch, tmp_path):
    for key in tuple(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv(contract.PORT_ENV, "8525")
    monkeypatch.setenv(contract.REVISION_ENV, "test-revision")
    monkeypatch.setenv("NOVEL_NAME_REVIEW_USERS", "reviewer@example.invalid")
    monkeypatch.setenv("NOVEL_NAME_REVIEW_ORIGINS", "http://testserver")
    monkeypatch.setenv("TAILNET_APP_ALLOWED_HOSTS", "testserver")
    monkeypatch.delenv("NOVEL_NAME_REVIEW_CONFIG", raising=False)
    monkeypatch.delenv(contract.STATE_DIR_ENV, raising=False)


@pytest.fixture
def store(tmp_path):
    return demo_store(tmp_path)


@pytest.fixture
def app(store):
    return create_app(store)


@pytest.fixture
async def client(app):
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
        base_url="http://testserver",
        headers=HEADERS,
    ) as client:
        yield client
