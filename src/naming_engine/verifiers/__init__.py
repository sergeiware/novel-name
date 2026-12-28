"""Stage 3 async rate-limited collision verifiers with tiered early-exit and global TTL cache."""

from __future__ import annotations

import asyncio
import time
from datetime import UTC, datetime, timedelta
from importlib.metadata import entry_points
from typing import Any, Protocol

import httpx

from naming_engine import __version__
from naming_engine.models import CollisionResult
from naming_engine.profiles import DomainProfile
from naming_engine.storage.adapter import StorageAdapter

DEFAULT_USER_AGENT = f"novel-name/{__version__} (+https://github.com/sergeiware/novel-name)"


class TokenBucket:
    """Async token-bucket rate limiter."""

    def __init__(self, rate_per_sec: float, burst: int = 1) -> None:
        self.rate = max(0.05, rate_per_sec)
        self.capacity = max(1, burst)
        self.tokens = float(self.capacity)
        self.updated = time.monotonic()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        while True:
            async with self._lock:
                now = time.monotonic()
                elapsed = now - self.updated
                self.updated = now
                self.tokens = min(self.capacity, self.tokens + elapsed * self.rate)
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return
                wait_s = (1.0 - self.tokens) / self.rate
            await asyncio.sleep(min(wait_s, 1.0))


async def request_with_backoff(
    client: httpx.AsyncClient,
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    limiter: TokenBucket | None = None,
    max_retries: int = 3,
    base_delay: float = 0.5,
) -> httpx.Response:
    last_exc: Exception | None = None
    for attempt in range(max_retries + 1):
        if limiter is not None:
            await limiter.acquire()
        try:
            resp = await client.request(method, url, headers=headers, params=params, json=json_body)
        except (httpx.TimeoutException, httpx.TransportError) as exc:
            last_exc = exc
            if attempt >= max_retries:
                raise
            await asyncio.sleep(base_delay * (2**attempt))
            continue
        if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
            retry_after = resp.headers.get("Retry-After")
            delay = base_delay * (2**attempt)
            if retry_after and retry_after.isdigit():
                delay = min(float(retry_after), 15.0)
            await asyncio.sleep(delay)
            continue
        return resp
    assert last_exc is not None
    raise last_exc


class VerifierAdapter(Protocol):
    surface: str
    default_ttl_days: int

    async def check_batch(
        self,
        names: list[str],
        client: httpx.AsyncClient,
        config: dict[str, Any],
    ) -> list[CollisionResult]: ...


_CUSTOM_VERIFIERS: dict[str, VerifierAdapter] = {}


def register_verifier(adapter: VerifierAdapter) -> None:
    """Register a custom collision verifier plugin at runtime."""
    _CUSTOM_VERIFIERS[adapter.surface] = adapter


def list_verifiers() -> dict[str, VerifierAdapter]:
    from naming_engine.verifiers.crates import CratesVerifier
    from naming_engine.verifiers.github import GitHubVerifier
    from naming_engine.verifiers.homebrew import HomebrewVerifier
    from naming_engine.verifiers.itch import ItchVerifier
    from naming_engine.verifiers.npm import NpmVerifier
    from naming_engine.verifiers.pypi import PypiVerifier
    from naming_engine.verifiers.rdap_dns import RdapDnsVerifier
    from naming_engine.verifiers.steam import SteamVerifier
    from naming_engine.verifiers.web_brand import WebBrandVerifier

    registry: dict[str, VerifierAdapter] = {
        "crates": CratesVerifier(),
        "pypi": PypiVerifier(),
        "npm": NpmVerifier(),
        "homebrew": HomebrewVerifier(),
        "github": GitHubVerifier(),
        "web_brand": WebBrandVerifier(),
        "steam": SteamVerifier(),
        "itch": ItchVerifier(),
        "domain_com": RdapDnsVerifier("com"),
        "domain_dev": RdapDnsVerifier("dev"),
        "domain_io": RdapDnsVerifier("io"),
        "domain_ai": RdapDnsVerifier("ai"),
        "domain_org": RdapDnsVerifier("org"),
    }
    for ep in entry_points(group="naming_engine.verifiers"):
        try:
            loaded = ep.load()
            instance = loaded() if isinstance(loaded, type) else loaded
            registry[getattr(instance, "surface", ep.name)] = instance
        except Exception:
            continue
    registry.update(_CUSTOM_VERIFIERS)
    return registry


def get_verifier(surface: str) -> VerifierAdapter:
    registry = list_verifiers()
    if surface not in registry:
        if surface.startswith("domain_") and len(surface) > 7:
            from naming_engine.verifiers.rdap_dns import RdapDnsVerifier

            return RdapDnsVerifier(surface[7:])
        known = ", ".join(sorted(registry))
        raise KeyError(f"Unknown verifier surface {surface!r}. Available: {known}")
    return registry[surface]


def _stamp_result(result: CollisionResult, ttl_days: int, now: datetime) -> CollisionResult:
    if result.checked_at is not None and result.expires_at is not None:
        return result
    effective_ttl = timedelta(minutes=15) if result.status == "error" else timedelta(days=ttl_days)
    return CollisionResult(
        normalized_name=result.normalized_name,
        surface=result.surface,
        status=result.status,
        evidence=result.evidence,
        from_cache=result.from_cache,
        checked_at=now,
        expires_at=now + effective_ttl,
    )


class AsyncVerificationRunner:
    """Runs tiered collision verification with global TTL caching and early exit."""

    def __init__(
        self,
        storage: StorageAdapter,
        profile: DomainProfile,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        timeout: float = 15.0,
        verifiers: dict[str, VerifierAdapter] | None = None,
    ) -> None:
        self.storage = storage
        self.profile = profile
        self.transport = transport
        self.timeout = timeout
        self._custom_verifiers = verifiers or {}

    def _adapter(self, surface: str) -> VerifierAdapter:
        if surface in self._custom_verifiers:
            return self._custom_verifiers[surface]
        return get_verifier(surface)

    async def verify_names(
        self,
        names: list[str],
        *,
        surfaces_override: list[str] | None = None,
        skip_cache: bool = False,
    ) -> dict[str, dict[str, CollisionResult]]:
        normalized = list(dict.fromkeys(n.strip().lower() for n in names if n.strip()))
        if not normalized:
            return {}

        ver_cfg = dict(self.profile.verification)
        ttl_map: dict[str, int] = dict(ver_cfg.get("ttl_days") or {})
        if surfaces_override:
            tiers = [
                {"name": "override", "surfaces": surfaces_override, "fail_statuses": ["taken"]}
            ]
        else:
            tiers = list(ver_cfg.get("tiers") or [])
            if not tiers:
                tiers = [
                    {
                        "name": "default",
                        "surfaces": ["homebrew", "crates", "pypi", "npm", "github"],
                        "fail_statuses": ["taken"],
                    }
                ]

        results: dict[str, dict[str, CollisionResult]] = {n: {} for n in normalized}
        active = list(normalized)

        async with httpx.AsyncClient(
            timeout=self.timeout,
            headers={"User-Agent": DEFAULT_USER_AGENT},
            transport=self.transport,
            follow_redirects=True,
        ) as client:
            for tier in tiers:
                if not active:
                    break
                tier_surfaces: list[str] = list(tier.get("surfaces") or [])
                fail_statuses = set(tier.get("fail_statuses") or ["taken"])
                now = datetime.now(UTC)
                cached = (
                    {}
                    if skip_cache
                    else self.storage.get_cached_collisions(active, tier_surfaces, now=now)
                )

                tasks = []
                for surface in tier_surfaces:
                    misses: list[str] = []
                    for name in active:
                        hit = cached.get((name, surface))
                        if hit is not None:
                            results[name][surface] = hit
                        else:
                            misses.append(name)
                    if misses:
                        adapter = self._adapter(surface)
                        tasks.append((surface, adapter, misses))

                if tasks:
                    batch_outputs = await asyncio.gather(
                        *(
                            adapter.check_batch(misses, client, ver_cfg)
                            for _, adapter, misses in tasks
                        )
                    )
                    to_cache: list[CollisionResult] = []
                    for (surface, adapter, _), batch_res in zip(tasks, batch_outputs, strict=True):
                        ttl_days = int(
                            ttl_map.get(surface, getattr(adapter, "default_ttl_days", 7))
                        )
                        for item in batch_res:
                            stamped = _stamp_result(item, ttl_days, now)
                            results[stamped.normalized_name][surface] = stamped
                            if stamped.status != "error":
                                to_cache.append(stamped)
                    if to_cache:
                        self.storage.put_cached_collisions(to_cache)

                next_active: list[str] = []
                for name in active:
                    failed = any(
                        results[name].get(s) is not None
                        and results[name][s].status in fail_statuses
                        for s in tier_surfaces
                    )
                    if not failed:
                        next_active.append(name)
                active = next_active

        return results


def classify_candidate_outcome(surface_results: dict[str, CollisionResult]) -> str:
    statuses = [res.status for res in surface_results.values()]
    if not statuses:
        return "filtered"
    if any(s in ("taken", "active_collision", "blocked") for s in statuses):
        return "eliminated_taken"
    if "error" in statuses and all(s in ("available", "error") for s in statuses):
        return "verification_incomplete"
    if any(s in ("soft_collision", "squatted_or_inactive") for s in statuses):
        return "verified_soft"
    return "verified_clean"
