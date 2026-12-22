"""GitHub repository search + org/user availability verifier."""

from __future__ import annotations

import asyncio
import os
from typing import Any

import httpx

from naming_engine.models import CollisionResult
from naming_engine.verifiers import TokenBucket, request_with_backoff


def _resolve_github_credential() -> str:
    for env_name in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    return ""


class GitHubVerifier:
    surface = "github"
    default_ttl_days = 7

    def __init__(self, *, auth_header: str | None = None, concurrency: int = 2) -> None:
        self._explicit_auth = auth_header
        self.concurrency = concurrency

    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/vnd.github+json"}
        if self._explicit_auth is not None:
            if self._explicit_auth:
                headers["Authorization"] = self._explicit_auth
            return headers
        cred = _resolve_github_credential()
        if cred:
            headers["Authorization"] = f"Bearer {cred}"
        return headers

    async def check_batch(
        self,
        names: list[str],
        client: httpx.AsyncClient,
        config: dict[str, Any],
    ) -> list[CollisionResult]:
        headers = self._headers()
        is_authenticated = "Authorization" in headers
        rate = 0.45 if is_authenticated else 0.14
        limiter = TokenBucket(rate, burst=2)
        sem = asyncio.Semaphore(self.concurrency)
        taken_stars = int(config.get("github_taken_min_stars", 50))
        soft_stars = int(config.get("github_soft_min_stars", 5))
        base_delay = float(config.get("retry_base_delay", 0.5))

        async def check_one(name: str) -> CollisionResult:
            search_url = "https://api.github.com/search/repositories"
            params = {"q": f"{name} in:name", "sort": "stars", "order": "desc", "per_page": 5}
            async with sem:
                try:
                    resp = await request_with_backoff(
                        client,
                        "GET",
                        search_url,
                        headers=headers,
                        params=params,
                        limiter=limiter,
                        base_delay=base_delay,
                    )
                except Exception as exc:
                    return CollisionResult(name, self.surface, "error", {"error": str(exc)})
            if resp.status_code != 200:
                return CollisionResult(
                    name, self.surface, "error", {"http_status": resp.status_code}
                )
            items = (resp.json() or {}).get("items") or []
            exact_hits = [
                {
                    "full_name": item.get("full_name", ""),
                    "stars": int(item.get("stargazers_count") or 0),
                    "description": str(item.get("description") or "")[:120],
                }
                for item in items
                if str(item.get("name") or "").lower() == name
            ]
            max_stars = max((h["stars"] for h in exact_hits), default=0)
            if max_stars >= taken_stars:
                status = "taken"
            elif max_stars >= soft_stars or len(exact_hits) >= 3:
                status = "soft_collision"
            else:
                status = "available"
            return CollisionResult(
                name,
                self.surface,
                status,
                {
                    "exact_hits": exact_hits[:5],
                    "max_exact_stars": max_stars,
                    "total_search_count": int((resp.json() or {}).get("total_count") or 0),
                },
            )

        return list(await asyncio.gather(*(check_one(n) for n in names)))
