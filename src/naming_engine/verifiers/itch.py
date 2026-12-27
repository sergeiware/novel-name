"""itch.io game title collision verifier."""

from __future__ import annotations

import asyncio
import html
import re
from typing import Any

import httpx

from naming_engine.models import CollisionResult
from naming_engine.verifiers import TokenBucket, request_with_backoff

_TITLE_LINK_RE = re.compile(
    r'<a[^>]*class="[^"]*title game_link[^"]*"[^>]*>(.*?)</a>',
    re.IGNORECASE | re.DOTALL,
)
_TAG_RE = re.compile(r"<[^>]+>")
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def _slug(text: str) -> str:
    return _NON_ALNUM.sub("", text.lower())


class ItchVerifier:
    surface = "itch"
    default_ttl_days = 14

    def __init__(self, *, rate_per_sec: float = 1.0, concurrency: int = 2) -> None:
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
            url = "https://itch.io/search"
            params = {"q": name, "classification": "game"}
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
            raw_titles = [
                html.unescape(_TAG_RE.sub("", m.group(1))).strip()
                for m in _TITLE_LINK_RE.finditer(resp.text)
            ]
            target = _slug(name)
            exact_hits: list[str] = []
            subtitle_hits: list[str] = []
            for title in raw_titles:
                t_lower = title.lower()
                if _slug(title) == target or t_lower == f"the {name}":
                    exact_hits.append(title)
                elif t_lower.startswith(f"{name}:") or t_lower.startswith(f"{name} -"):
                    subtitle_hits.append(title)
            if exact_hits:
                return CollisionResult(
                    name,
                    self.surface,
                    "soft_collision" if len(exact_hits) == 1 else "taken",
                    {"exact_hits": exact_hits[:5], "scanned": len(raw_titles)},
                )
            if subtitle_hits:
                return CollisionResult(
                    name,
                    self.surface,
                    "soft_collision",
                    {"subtitle_hits": subtitle_hits[:5], "scanned": len(raw_titles)},
                )
            return CollisionResult(
                name,
                self.surface,
                "available",
                {"scanned": len(raw_titles)},
            )

        return list(await asyncio.gather(*(check_one(n) for n in names)))
