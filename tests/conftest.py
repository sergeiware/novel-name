"""Shared fixtures for naming-engine Phase 1 tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from naming_engine.storage.adapter import StorageAdapter


@pytest.fixture
def storage(tmp_path: Path) -> StorageAdapter:
    db_path = tmp_path / "test_naming.db"
    adapter = StorageAdapter(db_url=f"sqlite:///{db_path}")
    adapter.init_db()
    return adapter
