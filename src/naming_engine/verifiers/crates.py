"""crates.io availability verifier with daily local index snapshot support."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any

import httpx

from naming_engine.index_snapshots import load_cached_crates, normalize_crate
from naming_engine.models import CollisionResult
from naming_engine.verifiers import TokenBucket, request_with_backoff

BULK_THRESHOLD = 10


class CratesVerifier:
    surface = "crates"
    default_ttl_days = 14

    def __init__(
        self,
        *,
        rate_per_sec: float = 2.0,
        concurrency: int = 4,
        cache_dir: Path | None = None,
    ) -> None:
        self.rate_per_sec = rate_per_sec
        self.concurrency = concurrency
        self.cache_dir = cache_dir
        self._mem_index: frozenset[str] | None = None

    async def check_batch(
        self,
        names: list[str],
        client: httpx.AsyncClient,
        config: dict[str, Any],
    ) -> list[CollisionResult]:
        if bool(config.get("crates_bulk_index", True)) and (
            self.cache_dir is not None or len(names) >= BULK_THRESHOLD
        ):
            bulk_index = self._mem_index or load_cached_crates(self.cache_dir)
            if bulk_index is not None:
                self._mem_index = bulk_index
                return [
                    CollisionResult(
                        name,
                        self.surface,
                        "taken" if normalize_crate(name) in bulk_index else "available",
                        {
                            "endpoint": "crates_local_index",
                            "taken": normalize_crate(name) in bulk_index,
                        },
                    )
                    for name in names
                ]

        limiter = TokenBucket(self.rate_per_sec, burst=max(1, self.concurrency))
        sem = asyncio.Semaphore(self.concurrency)
        base_delay = float(config.get("retry_base_delay", 0.5))

        async def check_one(name: str) -> CollisionResult:
            url = f"https://crates.io/api/v1/crates/{name}"
            async with sem:
                try:
                    resp = await request_with_backoff(
                        client, "GET", url, limiter=limiter, base_delay=base_delay
                    )
                except Exception as exc:
                    return CollisionResult(name, self.surface, "error", {"error": str(exc)})
            if resp.status_code == 404:
                return CollisionResult(name, self.surface, "available", {"http_status": 404})
            if resp.status_code == 200:
                crate = (resp.json() or {}).get("crate") or {}
                return CollisionResult(
                    name,
                    self.surface,
                    "taken",
                    {
                        "http_status": 200,
                        "downloads": crate.get("downloads", 0),
                        "max_version": crate.get("max_version", ""),
                    },
                )
            return CollisionResult(name, self.surface, "error", {"http_status": resp.status_code})

        return list(await asyncio.gather(*(check_one(n) for n in names)))
