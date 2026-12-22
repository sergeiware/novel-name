"""crates.io availability verifier."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from naming_engine.models import CollisionResult
from naming_engine.verifiers import TokenBucket, request_with_backoff


class CratesVerifier:
    surface = "crates"
    default_ttl_days = 14

    def __init__(self, *, rate_per_sec: float = 2.0, concurrency: int = 4) -> None:
        self.rate_per_sec = rate_per_sec
        self.concurrency = concurrency

    async def check_batch(
        self,
        names: list[str],
        client: httpx.AsyncClient,
        config: dict[str, Any],
    ) -> list[CollisionResult]:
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
