"""Steam Storefront title collision verifier."""

from __future__ import annotations

import asyncio
import re
from typing import Any

import httpx

from naming_engine.models import CollisionResult
from naming_engine.verifiers import TokenBucket, request_with_backoff

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _slug(text: str) -> str:
    return _NON_ALNUM.sub("", text.lower())


class SteamVerifier:
    surface = "steam"
    default_ttl_days = 14

    def __init__(self, *, rate_per_sec: float = 1.5, concurrency: int = 3) -> None:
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
            url = "https://store.steampowered.com/api/storesearch/"
            params = {"term": name, "l": "english", "cc": "US"}
            async with sem:
                try:
                    resp = await request_with_backoff(
                        client, "GET", url, params=params, limiter=limiter, base_delay=base_delay
                    )
                except Exception as exc:
                    return CollisionResult(name, self.surface, "error", {"error": str(exc)})
            if resp.status_code != 200:
                return CollisionResult(
                    name, self.surface, "error", {"http_status": resp.status_code}
                )
            payload = resp.json() or {}
            items = payload.get("items") or []
            target = _slug(name)
            exact_hits: list[dict[str, Any]] = []
            subtitle_hits: list[dict[str, Any]] = []
            for item in items:
                title = str(item.get("name") or "")
                title_lower = title.strip().lower()
                title_slug = _slug(title)
                entry = {
                    "id": item.get("id"),
                    "name": title,
                    "type": item.get("type", "app"),
                }
                if title_slug == target or title_lower == f"the {name}":
                    exact_hits.append(entry)
                elif title_lower.startswith(f"{name}:") or title_lower.startswith(f"{name} -"):
                    subtitle_hits.append(entry)
            if exact_hits:
                return CollisionResult(
                    name,
                    self.surface,
                    "taken",
                    {"exact_hits": exact_hits[:5], "total": int(payload.get("total") or 0)},
                )
            if subtitle_hits:
                return CollisionResult(
                    name,
                    self.surface,
                    "soft_collision",
                    {"subtitle_hits": subtitle_hits[:5], "total": int(payload.get("total") or 0)},
                )
            return CollisionResult(
                name,
                self.surface,
                "available",
                {"total": int(payload.get("total") or 0)},
            )

        return list(await asyncio.gather(*(check_one(n) for n in names)))
