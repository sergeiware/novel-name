"""Shared fixtures for naming-engine Phase 1 tests."""

from __future__ import annotations

from pathlib import Path

import pytest
import wn

from naming_engine.storage.adapter import StorageAdapter


@pytest.fixture(scope="session", autouse=True)
def wordnet(tmp_path_factory: pytest.TempPathFactory) -> None:
    """Install the committed WordNet subset, so no test reads or downloads the real one."""
    wn.config.data_directory = tmp_path_factory.mktemp("wn")
    subset = Path(__file__).resolve().parent / "data" / "oewn-subset.xml.gz"
    wn.add(subset, progress_handler=None)


@pytest.fixture
def storage(tmp_path: Path) -> StorageAdapter:
    db_path = tmp_path / "test_naming.db"
    adapter = StorageAdapter(db_url=f"sqlite:///{db_path}")
    adapter.init_db()
    return adapter
