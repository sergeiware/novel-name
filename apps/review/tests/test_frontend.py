from __future__ import annotations

import os
import signal
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def run_node(*args):
    process = subprocess.Popen(
        ["node", *args],
        cwd=ROOT,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    try:
        output, _ = process.communicate(timeout=60)
        assert process.returncode == 0, output
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()


@pytest.mark.tailnet_app_kit_clause("WA-11")
def test_icons_match_the_committed_source():
    run_node("node_modules/@tailnet-app-kit/core/js/icons-cli.js", "--check", "--dir", ".")


@pytest.mark.tailnet_app_kit_clause("WA-13", "WA-14", "WA-15", "WA-16")
def test_real_frontend_bundle_controls_and_live_updates():
    run_node(
        "node_modules/vitest/vitest.mjs", "run", "--configLoader", "native", "tests/js/page.test.js"
    )
    assert not any("sw.js" in p.name or "workbox" in p.name for p in (ROOT / "dist").rglob("*"))


def test_ranked_queue_parity():
    run_node(
        "node_modules/vitest/vitest.mjs",
        "run",
        "--configLoader",
        "native",
        "tests/js/queue.test.js",
    )
