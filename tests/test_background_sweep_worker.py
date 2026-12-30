from __future__ import annotations

from pathlib import Path

from naming_engine import pipeline
from naming_engine.review_queue import BackgroundSweepWorker
from naming_engine.storage.adapter import StorageAdapter


def test_background_sweep_worker_calls_real_pipeline_generate_and_verify(
    tmp_path: Path, monkeypatch
) -> None:
    store = StorageAdapter(f"sqlite:///{tmp_path / 'naming.db'}")
    store.init_db()
    store.ensure_project("demo-sweep", "oss-creative", {"description": "test"})

    calls: list[tuple[str, str]] = []

    def fake_generate(s, slug, **kwargs):
        calls.append(("generate", slug))
        return {"inserted": 4}

    def fake_verify(s, slug, **kwargs):
        calls.append(("verify", slug))
        return {"checked": 4}

    monkeypatch.setattr(pipeline, "generate", fake_generate)
    monkeypatch.setattr(pipeline, "verify", fake_verify)

    worker = BackgroundSweepWorker(store, project_slug="demo-sweep", min_buffer=5, verify_batch=10)
    results = worker.run_once()
    assert len(results) == 1
    assert "error" not in results[0]
    assert results[0]["generated"] == 4
    assert results[0]["verified"] == 4
    assert calls == [("generate", "demo-sweep"), ("verify", "demo-sweep")]
