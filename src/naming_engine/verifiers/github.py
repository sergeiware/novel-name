"""GitHub repository verifier using GraphQL batching when authenticated and REST fallback."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
from datetime import UTC, datetime
from functools import cache
from typing import Any

import httpx

from naming_engine.models import CollisionResult
from naming_engine.verifiers import TokenBucket, request_with_backoff


@cache
def _gh_cli_token() -> str:
    try:
        proc = subprocess.run(
            ["gh", "auth", "token"],
            capture_output=True,
            text=True,
            timeout=2.0,
            check=False,
        )
    except OSError:
        return ""
    return proc.stdout.strip() if proc.returncode == 0 else ""


def _resolve_github_credential() -> str:
    for env_name in ("GITHUB_TOKEN", "GH_TOKEN"):
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    return _gh_cli_token()


def _repo_age_days(pushed_at: str | None, now: datetime) -> int | None:
    if not pushed_at:
        return None
    try:
        dt = datetime.fromisoformat(pushed_at.replace("Z", "+00:00"))
    except ValueError:
        return None
    return max(0, (now - dt).days)


def _grade_hits(
    name: str,
    surface: str,
    raw_items: list[dict[str, Any]],
    total_count: int,
    *,
    now: datetime,
    taken_stars: int,
    soft_stars: int,
    stale_days: int,
    archived_taken_stars: int,
) -> CollisionResult:
    exact_hits: list[dict[str, Any]] = []
    for item in raw_items:
        if str(item.get("name") or "").lower() != name:
            continue
        pushed = item.get("pushed_at")
        age = _repo_age_days(pushed if isinstance(pushed, str) else None, now)
        archived = bool(item.get("archived", False))
        stars = int(item.get("stars") or 0)
        weak = archived or (age is not None and age >= stale_days) or stars < soft_stars
        exact_hits.append(
            {
                "full_name": item.get("full_name", ""),
                "stars": stars,
                "archived": archived,
                "fork": bool(item.get("fork", False)),
                "pushed_at": str(pushed or "")[:10],
                "age_days": age,
                "weak": weak,
                "description": str(item.get("description") or "")[:120],
            }
        )
    active_stars = max(
        (
            h["stars"]
            for h in exact_hits
            if not h["archived"] and (h["age_days"] is None or h["age_days"] < stale_days)
        ),
        default=0,
    )
    max_stars = max((h["stars"] for h in exact_hits), default=0)
    if active_stars >= taken_stars or max_stars >= archived_taken_stars:
        status = "taken"
        grade = "strong_collision"
    elif exact_hits and (max_stars >= soft_stars or len(exact_hits) >= 3):
        status = "soft_collision"
        grade = "weak_collision"
    elif exact_hits:
        status = "available"
        grade = "negligible_collision"
    else:
        status = "available"
        grade = "clear"
    return CollisionResult(
        name,
        surface,
        status,
        {
            "grade": grade,
            "exact_hits": exact_hits[:5],
            "max_exact_stars": max_stars,
            "max_active_stars": active_stars,
            "total_search_count": total_count,
        },
    )


def _build_graphql_query(batch: list[str]) -> str:
    parts = []
    for idx, name in enumerate(batch):
        q = json.dumps(f"{name} in:name sort:stars-desc")
        parts.append(
            f"q{idx}: search(query: {q}, type: REPOSITORY, first: 5) {{"
            " repositoryCount nodes { ... on Repository {"
            " name nameWithOwner stargazerCount isArchived isFork pushedAt description"
            " } } }"
        )
    return "query { " + " ".join(parts) + " }"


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
        use_graphql = bool(config.get("github_use_graphql", True)) and is_authenticated
        taken_stars = int(config.get("github_taken_min_stars", 50))
        soft_stars = int(config.get("github_soft_min_stars", 5))
        stale_days = int(config.get("github_stale_days", 365 * 3))
        archived_taken_stars = int(config.get("github_archived_taken_min_stars", 5000))
        base_delay = float(config.get("retry_base_delay", 0.5))
        now = datetime.now(UTC)

        if use_graphql and names:
            batch_size = max(1, int(config.get("github_graphql_batch_size", 15)))
            limiter = TokenBucket(1.0, burst=2)
            results: list[CollisionResult] = []
            for start in range(0, len(names), batch_size):
                chunk = names[start : start + batch_size]
                query = _build_graphql_query(chunk)
                try:
                    resp = await request_with_backoff(
                        client,
                        "POST",
                        "https://api.github.com/graphql",
                        headers=headers,
                        json_body={"query": query},
                        limiter=limiter,
                        base_delay=base_delay,
                    )
                except Exception as exc:
                    results.extend(
                        CollisionResult(n, self.surface, "error", {"error": str(exc)})
                        for n in chunk
                    )
                    continue
                if resp.status_code != 200:
                    results.extend(
                        CollisionResult(n, self.surface, "error", {"http_status": resp.status_code})
                        for n in chunk
                    )
                    continue
                data = (resp.json() or {}).get("data") or {}
                for idx, name in enumerate(chunk):
                    entry = data.get(f"q{idx}") or {}
                    raw_items = [
                        {
                            "name": node.get("name"),
                            "full_name": node.get("nameWithOwner", ""),
                            "stars": node.get("stargazerCount") or 0,
                            "archived": bool(node.get("isArchived", False)),
                            "fork": bool(node.get("isFork", False)),
                            "pushed_at": node.get("pushedAt"),
                            "description": node.get("description"),
                        }
                        for node in (entry.get("nodes") or [])
                        if isinstance(node, dict) and node.get("name")
                    ]
                    results.append(
                        _grade_hits(
                            name,
                            self.surface,
                            raw_items,
                            int(entry.get("repositoryCount") or 0),
                            now=now,
                            taken_stars=taken_stars,
                            soft_stars=soft_stars,
                            stale_days=stale_days,
                            archived_taken_stars=archived_taken_stars,
                        )
                    )
            return results

        rate = 0.40 if is_authenticated else 0.14
        limiter = TokenBucket(rate, burst=2)
        sem = asyncio.Semaphore(self.concurrency)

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
            payload = resp.json() or {}
            raw_items = [
                {
                    "name": item.get("name"),
                    "full_name": item.get("full_name", ""),
                    "stars": item.get("stargazers_count") or 0,
                    "archived": bool(item.get("archived", False)),
                    "fork": bool(item.get("fork", False)),
                    "pushed_at": item.get("pushed_at"),
                    "description": item.get("description"),
                }
                for item in (payload.get("items") or [])
            ]
            return _grade_hits(
                name,
                self.surface,
                raw_items,
                int(payload.get("total_count") or 0),
                now=now,
                taken_stars=taken_stars,
                soft_stars=soft_stars,
                stale_days=stale_days,
                archived_taken_stars=archived_taken_stars,
            )

        return list(await asyncio.gather(*(check_one(n) for n in names)))
