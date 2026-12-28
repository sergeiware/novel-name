"""PyPI availability verifier with PEP 503 bulk /simple/ index snapshot cache."""

from __future__ import annotations

import asyncio
import os
import re
import time
from pathlib import Path
from typing import Any

import httpx

from naming_engine.models import CollisionResult
from naming_engine.verifiers import TokenBucket, request_with_backoff

PYPI_SIMPLE_INDEX_URL = "https://pypi.org/simple/"
INDEX_TTL_SECONDS = 24 * 3600
BULK_THRESHOLD = 10
_PEP503_RE = re.compile(r"[-_.]+")


def normalize_pep503(name: str) -> str:
    return _PEP503_RE.sub("-", name).lower()


def default_pypi_cache_file(cache_dir: Path | None = None) -> Path:
    if cache_dir is None:
        xdg = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
        cache_dir = Path(xdg) / "novel-name"
    return cache_dir / "pypi-simple-index.txt"


def load_cached_pypi_index(cache_dir: Path | None = None) -> frozenset[str] | None:
    """Return the local PEP 503 PyPI name set if a fresh snapshot is on disk, else None."""
    cache_file = default_pypi_cache_file(cache_dir)
    if not cache_file.is_file():
        return None
    if time.time() - cache_file.stat().st_mtime >= INDEX_TTL_SECONDS:
        return None
    lines = cache_file.read_text(encoding="utf-8").splitlines()
    return frozenset(line for line in lines if line)


class PypiVerifier:
    surface = "pypi"
    default_ttl_days = 14

    def __init__(
        self,
        *,
        rate_per_sec: float = 8.0,
        concurrency: int = 8,
        cache_dir: Path | None = None,
    ) -> None:
        self.rate_per_sec = rate_per_sec
        self.concurrency = concurrency
        self.cache_dir = cache_dir
        self._mem_index: frozenset[str] | None = None

    async def _load_bulk_index(
        self, client: httpx.AsyncClient, config: dict[str, Any]
    ) -> frozenset[str] | None:
        if self._mem_index is not None:
            return self._mem_index
        cached = load_cached_pypi_index(self.cache_dir)
        if cached is not None:
            self._mem_index = cached
            return cached
        base_delay = float(config.get("retry_base_delay", 0.5))
        try:
            resp = await request_with_backoff(
                client,
                "GET",
                PYPI_SIMPLE_INDEX_URL,
                headers={"Accept": "application/vnd.pypi.simple.v1+json"},
                base_delay=base_delay,
            )
        except Exception:
            return None
        if resp.status_code != 200:
            return None
        try:
            payload = resp.json() or {}
            projects = payload.get("projects") or []
            if not projects:
                return None
            names = frozenset(
                normalize_pep503(str(item["name"]))
                for item in projects
                if isinstance(item, dict) and item.get("name")
            )
        except Exception:
            return None
        cache_file = default_pypi_cache_file(self.cache_dir)
        cache_file.parent.mkdir(parents=True, exist_ok=True)
        cache_file.write_text("\n".join(sorted(names)) + "\n", encoding="utf-8")
        self._mem_index = names
        return names

    async def check_batch(
        self,
        names: list[str],
        client: httpx.AsyncClient,
        config: dict[str, Any],
    ) -> list[CollisionResult]:
        use_bulk = bool(config.get("pypi_bulk_index", True))
        if use_bulk and len(names) >= BULK_THRESHOLD:
            bulk_index = await self._load_bulk_index(client, config)
            if bulk_index is not None:
                results: list[CollisionResult] = []
                for name in names:
                    taken = normalize_pep503(name) in bulk_index
                    results.append(
                        CollisionResult(
                            name,
                            self.surface,
                            "taken" if taken else "available",
                            {"endpoint": "simple_bulk_index", "taken": taken},
                        )
                    )
                return results

        limiter = TokenBucket(self.rate_per_sec, burst=max(1, self.concurrency))
        sem = asyncio.Semaphore(self.concurrency)
        base_delay = float(config.get("retry_base_delay", 0.5))

        async def check_one(name: str) -> CollisionResult:
            # PEP 503 Simple API: /pypi/{name}/json returns 404 for registered projects
            # that have zero uploaded files, whereas /simple/{name}/ returns 200.
            url = f"https://pypi.org/simple/{name}/"
            headers = {"Accept": "application/vnd.pypi.simple.v1+json"}
            async with sem:
                try:
                    resp = await request_with_backoff(
                        client,
                        "GET",
                        url,
                        headers=headers,
                        limiter=limiter,
                        base_delay=base_delay,
                    )
                except Exception as exc:
                    return CollisionResult(name, self.surface, "error", {"error": str(exc)})
            if resp.status_code == 404:
                return CollisionResult(name, self.surface, "available", {"http_status": 404})
            if resp.status_code == 200:
                evidence: dict[str, Any] = {"http_status": 200, "endpoint": "simple"}
                try:
                    payload = resp.json() or {}
                    files = payload.get("files") or []
                    evidence["file_count"] = len(files)
                    if not files:
                        evidence["empty_project"] = True
                except Exception:
                    pass
                return CollisionResult(name, self.surface, "taken", evidence)
            return CollisionResult(name, self.surface, "error", {"http_status": resp.status_code})

        return list(await asyncio.gather(*(check_one(n) for n in names)))
