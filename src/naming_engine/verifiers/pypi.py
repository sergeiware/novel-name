"""PyPI availability verifier."""

from __future__ import annotations

import asyncio
from typing import Any

import httpx

from naming_engine.models import CollisionResult
from naming_engine.verifiers import TokenBucket, request_with_backoff


class PypiVerifier:
    surface = "pypi"
    default_ttl_days = 14

    def __init__(self, *, rate_per_sec: float = 8.0, concurrency: int = 8) -> None:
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
