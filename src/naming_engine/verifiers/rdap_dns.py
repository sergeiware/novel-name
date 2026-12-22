"""Free IANA RDAP + DNS fallback domain availability verifier."""

from __future__ import annotations

import asyncio
import socket
from typing import Any

import httpx

from naming_engine.models import CollisionResult
from naming_engine.verifiers import TokenBucket, request_with_backoff

RDAP_ENDPOINTS: dict[str, str] = {
    "com": "https://rdap.verisign.com/com/v1/domain/{domain}",
    "net": "https://rdap.verisign.com/net/v1/domain/{domain}",
    "org": "https://rdap.publicinterestregistry.org/rdap/domain/{domain}",
    "dev": "https://pubapi.registry.google/rdap/domain/{domain}",
    "app": "https://pubapi.registry.google/rdap/domain/{domain}",
    "io": "https://rdap.nic.io/domain/{domain}",
    "ai": "https://rdap.identitydigital.services/rdap/domain/{domain}",
}


async def _dns_resolves(domain: str) -> bool:
    try:
        await asyncio.to_thread(socket.getaddrinfo, domain, None)
        return True
    except socket.gaierror:
        return False
    except Exception:
        return False


class RdapDnsVerifier:
    """Checks domain registration via public RDAP with DNS fallback."""

    default_ttl_days = 14

    def __init__(
        self, tld: str = "com", *, rate_per_sec: float = 2.0, concurrency: int = 4
    ) -> None:
        self.tld = tld.lstrip(".").lower()
        self.surface = f"domain_{self.tld}"
        self.rate_per_sec = rate_per_sec
        self.concurrency = concurrency

    async def check_batch(
        self,
        names: list[str],
        client: httpx.AsyncClient,
        config: dict[str, Any],
    ) -> list[CollisionResult]:
        limiter = TokenBucket(self.rate_per_sec, burst=self.concurrency)
        sem = asyncio.Semaphore(self.concurrency)
        base_delay = float(config.get("retry_base_delay", 0.5))
        endpoint_tpl = RDAP_ENDPOINTS.get(self.tld)

        async def check_one(name: str) -> CollisionResult:
            domain = f"{name}.{self.tld}"
            if endpoint_tpl:
                url = endpoint_tpl.format(domain=domain)
                async with sem:
                    try:
                        resp = await request_with_backoff(
                            client,
                            "GET",
                            url,
                            limiter=limiter,
                            base_delay=base_delay,
                        )
                        if resp.status_code == 404:
                            return CollisionResult(
                                name,
                                self.surface,
                                "available",
                                {"domain": domain, "method": "rdap", "http_status": 404},
                            )
                        if resp.status_code == 200:
                            return CollisionResult(
                                name,
                                self.surface,
                                "taken",
                                {"domain": domain, "method": "rdap", "http_status": 200},
                            )
                    except Exception:
                        pass

            resolves = await _dns_resolves(domain)
            if resolves:
                return CollisionResult(
                    name,
                    self.surface,
                    "taken",
                    {"domain": domain, "method": "dns_fallback", "resolves": True},
                )
            return CollisionResult(
                name,
                self.surface,
                "available",
                {"domain": domain, "method": "dns_fallback", "resolves": False},
            )

        return list(await asyncio.gather(*(check_one(n) for n in names)))
