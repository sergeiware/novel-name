"""Free web, HuggingFace, and Wikidata brand/AI-space collision verifier."""

from __future__ import annotations

import asyncio
import html
import re
from datetime import UTC, datetime
from typing import Any

import httpx

from naming_engine.models import CollisionResult
from naming_engine.verifiers import TokenBucket, request_with_backoff

DEFAULT_WEB_TLDS: tuple[str, ...] = ("ai", "io", "dev")
MAX_HTML_BYTES = 16_384

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_META_DESC_RE = re.compile(
    r'<meta[^>]+(?:name|property)=["\'](?:description|og:description)["\'][^>]+content=["\'](.*?)["\']'
    r'|<meta[^>]+content=["\'](.*?)["\'][^>]+(?:name|property)=["\'](?:description|og:description)["\']',
    re.IGNORECASE | re.DOTALL,
)
_WHITESPACE_RE = re.compile(r"\s+")

_PARKED_PHRASES: tuple[str, ...] = (
    "domain is for sale",
    "this domain is for sale",
    "domain may be for sale",
    "buy this domain",
    "inquire about this domain",
    "parked domain",
    "domain parking",
    "hugedomains",
    "sedo domain",
    "dan.com",
    "afternic",
    "godaddy",
    "namecheap",
    "porkbun",
    "bodis",
    "undeveloped",
    "domain expired",
    "this domain has expired",
    "coming soon",
    "under construction",
    "site not found",
    "page not found",
    "404 not found",
    "default web site page",
    "welcome to nginx",
    "apache2 ubuntu default page",
)

_TECH_AI_SIGNALS: tuple[str, ...] = (
    "artificial intelligence",
    "machine learning",
    "language model",
    "deep learning",
    "open source",
    "open-source",
    "developer",
    "software",
    "platform",
    "cloud",
    "saas",
    "startup",
    "automation",
    "workflow",
    "assistant",
    "copilot",
    "inference",
    "analytics",
    "database",
    "workspace",
    "devtools",
    "framework",
    "infrastructure",
    "observability",
    "orchestration",
    "enterprise",
    "engineering",
    "security",
    "runtime",
    "compiler",
    "computing",
    "algorithm",
    "chatbot",
    "neural",
    "vector",
    "coding",
    "agent",
    "model",
    "llm",
    "api",
    "sdk",
    "cli",
    "gpu",
    "ai",
)

_WIKIDATA_STRONG_SIGNALS: tuple[str, ...] = (
    "software",
    "company",
    "startup",
    "corporation",
    "technology",
    "artificial intelligence",
    "language model",
    "machine learning",
    "chatbot",
    "application",
    "platform",
    "programming",
    "framework",
    "library",
    "service",
    "cloud",
    "database",
    "operating system",
    "search engine",
    "web browser",
    "open-source",
    "open source",
    "saas",
    "developer",
    "computer",
    "algorithm",
    "computing",
    "trademark",
    "brand",
    "tool",
)

_WIKIDATA_SOFT_SIGNALS: tuple[str, ...] = (
    "organization",
    "organisation",
    "manufacturer",
    "enterprise",
    "firm",
    "publisher",
    "network",
    "product",
    "video game",
)


def _clean_text(raw: str) -> str:
    return _WHITESPACE_RE.sub(" ", html.unescape(raw)).strip()


def _extract_html_summary(body: str) -> tuple[str, str]:
    snippet = body[:MAX_HTML_BYTES]
    title_match = _TITLE_RE.search(snippet)
    title = _clean_text(title_match.group(1))[:140] if title_match else ""
    desc = ""
    desc_match = _META_DESC_RE.search(snippet)
    if desc_match:
        desc = _clean_text(desc_match.group(1) or desc_match.group(2) or "")[:200]
    return title, desc


def _is_parked_page(title: str, desc: str, body: str) -> bool:
    combined = f"{title} {desc} {body[:2048]}".lower()
    if any(phrase in combined for phrase in _PARKED_PHRASES):
        return True
    return bool(not title and len(body.strip()) < 200)


def _has_signal(text: str, signals: tuple[str, ...]) -> bool:
    low = text.lower()
    for sig in signals:
        if " " in sig or "-" in sig:
            if sig in low:
                return True
        elif re.search(rf"\b{re.escape(sig)}\b", low):
            return True
    return False


class WebBrandVerifier:
    """Checks free web (.ai/.io/.dev), HuggingFace, and Wikidata brand collisions."""

    surface = "web_brand"
    default_ttl_days = 7

    def __init__(
        self,
        *,
        tlds: tuple[str, ...] = DEFAULT_WEB_TLDS,
        web_rate_per_sec: float = 2.0,
        api_rate_per_sec: float = 1.5,
        concurrency: int = 4,
        web_timeout: float = 6.0,
    ) -> None:
        self.tlds = tlds
        self.web_rate_per_sec = web_rate_per_sec
        self.api_rate_per_sec = api_rate_per_sec
        self.concurrency = concurrency
        self.web_timeout = web_timeout

    async def _probe_web_tld(
        self,
        name: str,
        tld: str,
        client: httpx.AsyncClient,
        limiter: TokenBucket,
        sem: asyncio.Semaphore,
    ) -> tuple[str, dict[str, Any] | None, str | None]:
        source = f"web:{tld}"
        url = f"https://{name}.{tld}"
        async with sem:
            await limiter.acquire()
            try:
                resp = await client.get(url, timeout=self.web_timeout)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                return source, None, f"{source}: {type(exc).__name__}"
            except Exception as exc:
                return source, None, f"{source}: {exc}"

        if resp.status_code >= 400:
            return source, None, None

        content_type = str(resp.headers.get("content-type") or "").lower()
        if content_type and not any(
            ct in content_type for ct in ("text/html", "application/xhtml", "text/plain")
        ):
            return source, None, None

        body = resp.text[:MAX_HTML_BYTES]
        title, desc = _extract_html_summary(body)
        if _is_parked_page(title, desc, body):
            return source, None, None

        combined = f"{title} {desc}"
        is_tech = _has_signal(combined, _TECH_AI_SIGNALS)
        severity = "taken" if (tld in ("ai", "dev") or is_tech) else "soft_collision"
        detail = desc or title or f"Active https://{name}.{tld} site"
        hit = {
            "source": source,
            "severity": severity,
            "title": title or f"{name}.{tld}",
            "url": str(resp.url),
            "detail": detail[:180],
            "http_status": resp.status_code,
        }
        return source, hit, None

    async def _probe_hf_org(
        self,
        name: str,
        client: httpx.AsyncClient,
        limiter: TokenBucket,
        sem: asyncio.Semaphore,
        base_delay: float,
    ) -> tuple[str, dict[str, Any] | None, str | None]:
        source = "huggingface:org"
        url = f"https://huggingface.co/api/organizations/{name}/overview"
        async with sem:
            try:
                resp = await request_with_backoff(
                    client,
                    "GET",
                    url,
                    limiter=limiter,
                    max_retries=2,
                    base_delay=base_delay,
                )
            except Exception as exc:
                return source, None, f"{source}: {exc}"

        if resp.status_code == 404:
            return source, None, None
        if resp.status_code != 200:
            return source, None, f"{source}: http {resp.status_code}"

        data = resp.json() if resp.content else {}
        if not isinstance(data, dict):
            return source, None, None
        org_name = str(data.get("name") or "").strip()
        if org_name.lower() != name:
            return source, None, None

        fullname = str(data.get("fullname") or org_name)
        num_models = int(data.get("numModels") or 0)
        num_spaces = int(data.get("numSpaces") or 0)
        hit = {
            "source": source,
            "severity": "taken",
            "title": fullname,
            "url": f"https://huggingface.co/{org_name}",
            "detail": f"HuggingFace org ({num_models} models, {num_spaces} spaces)",
        }
        return source, hit, None

    async def _probe_hf_models(
        self,
        name: str,
        client: httpx.AsyncClient,
        limiter: TokenBucket,
        sem: asyncio.Semaphore,
        base_delay: float,
        taken_downloads: int,
        taken_likes: int,
    ) -> tuple[str, dict[str, Any] | None, str | None]:
        source = "huggingface:models"
        url = "https://huggingface.co/api/models"
        params = {"search": name, "sort": "downloads", "direction": "-1", "limit": 5}
        async with sem:
            try:
                resp = await request_with_backoff(
                    client,
                    "GET",
                    url,
                    params=params,
                    limiter=limiter,
                    max_retries=2,
                    base_delay=base_delay,
                )
            except Exception as exc:
                return source, None, f"{source}: {exc}"

        if resp.status_code != 200:
            return source, None, f"{source}: http {resp.status_code}"

        items = resp.json() if resp.content else []
        if not isinstance(items, list):
            return source, None, None

        best: dict[str, Any] | None = None
        for item in items:
            if not isinstance(item, dict):
                continue
            model_id = str(item.get("id") or item.get("modelId") or "").strip()
            if not model_id:
                continue
            parts = model_id.lower().split("/")
            short_name = parts[-1]
            owner = parts[0] if len(parts) > 1 else ""
            if short_name != name and owner != name:
                continue
            downloads = int(item.get("downloads") or 0)
            likes = int(item.get("likes") or 0)
            severity = (
                "taken"
                if (downloads >= taken_downloads or likes >= taken_likes)
                else "soft_collision"
            )
            candidate = {
                "source": source,
                "severity": severity,
                "title": model_id,
                "url": f"https://huggingface.co/{model_id}",
                "detail": f"HuggingFace model ({downloads} downloads, {likes} likes)",
                "_score": (1 if severity == "taken" else 0, downloads, likes),
            }
            if best is None or candidate["_score"] > best["_score"]:
                best = candidate

        if best is not None:
            best.pop("_score", None)
        return source, best, None

    async def _probe_hf_spaces(
        self,
        name: str,
        client: httpx.AsyncClient,
        limiter: TokenBucket,
        sem: asyncio.Semaphore,
        base_delay: float,
        taken_likes: int,
    ) -> tuple[str, dict[str, Any] | None, str | None]:
        source = "huggingface:spaces"
        url = "https://huggingface.co/api/spaces"
        params = {"search": name, "sort": "likes", "direction": "-1", "limit": 5}
        async with sem:
            try:
                resp = await request_with_backoff(
                    client,
                    "GET",
                    url,
                    params=params,
                    limiter=limiter,
                    max_retries=2,
                    base_delay=base_delay,
                )
            except Exception as exc:
                return source, None, f"{source}: {exc}"

        if resp.status_code != 200:
            return source, None, f"{source}: http {resp.status_code}"

        items = resp.json() if resp.content else []
        if not isinstance(items, list):
            return source, None, None

        best: dict[str, Any] | None = None
        for item in items:
            if not isinstance(item, dict):
                continue
            space_id = str(item.get("id") or "").strip()
            if not space_id:
                continue
            parts = space_id.lower().split("/")
            short_name = parts[-1]
            owner = parts[0] if len(parts) > 1 else ""
            if short_name != name and owner != name:
                continue
            likes = int(item.get("likes") or 0)
            severity = "taken" if likes >= taken_likes else "soft_collision"
            candidate = {
                "source": source,
                "severity": severity,
                "title": space_id,
                "url": f"https://huggingface.co/spaces/{space_id}",
                "detail": f"HuggingFace space ({likes} likes)",
                "_score": (1 if severity == "taken" else 0, likes),
            }
            if best is None or candidate["_score"] > best["_score"]:
                best = candidate

        if best is not None:
            best.pop("_score", None)
        return source, best, None

    async def _probe_wikidata(
        self,
        name: str,
        client: httpx.AsyncClient,
        limiter: TokenBucket,
        sem: asyncio.Semaphore,
        base_delay: float,
    ) -> tuple[str, dict[str, Any] | None, str | None]:
        source = "wikidata"
        url = "https://www.wikidata.org/w/api.php"
        params = {
            "action": "wbsearchentities",
            "search": name,
            "language": "en",
            "format": "json",
            "limit": 5,
        }
        async with sem:
            try:
                resp = await request_with_backoff(
                    client,
                    "GET",
                    url,
                    params=params,
                    limiter=limiter,
                    max_retries=2,
                    base_delay=base_delay,
                )
            except Exception as exc:
                return source, None, f"{source}: {exc}"

        if resp.status_code != 200:
            return source, None, f"{source}: http {resp.status_code}"

        payload = resp.json() if resp.content else {}
        entries = payload.get("search") if isinstance(payload, dict) else []
        if not isinstance(entries, list):
            return source, None, None

        best: dict[str, Any] | None = None
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            label = str(entry.get("label") or "").strip()
            aliases = [str(a).strip().lower() for a in (entry.get("aliases") or [])]
            if label.lower() != name and name not in aliases:
                continue
            desc = str(entry.get("description") or "").strip()
            if not desc:
                continue
            if _has_signal(desc, _WIKIDATA_STRONG_SIGNALS):
                severity = "taken"
            elif _has_signal(desc, _WIKIDATA_SOFT_SIGNALS):
                severity = "soft_collision"
            else:
                continue
            qid = str(entry.get("id") or "")
            concept_uri = str(
                entry.get("concepturi") or f"https://www.wikidata.org/wiki/{qid}"
            )
            candidate = {
                "source": source,
                "severity": severity,
                "title": f"{label} ({qid})" if qid else label,
                "url": concept_uri,
                "detail": desc[:180],
                "_rank": 1 if severity == "taken" else 0,
            }
            if best is None or candidate["_rank"] > best["_rank"]:
                best = candidate

        if best is not None:
            best.pop("_rank", None)
        return source, best, None

    async def check_batch(
        self,
        names: list[str],
        client: httpx.AsyncClient,
        config: dict[str, Any],
    ) -> list[CollisionResult]:
        raw_tlds = config.get("web_brand_tlds") or self.tlds
        tlds = tuple(str(t).lstrip(".").lower() for t in raw_tlds)
        base_delay = float(config.get("retry_base_delay", 0.5))
        hf_taken_downloads = int(config.get("hf_taken_min_downloads", 500))
        hf_taken_likes = int(config.get("hf_taken_min_likes", 25))
        hf_space_likes = int(config.get("hf_space_taken_min_likes", 25))

        web_limiter = TokenBucket(self.web_rate_per_sec, burst=self.concurrency)
        api_limiter = TokenBucket(self.api_rate_per_sec, burst=max(2, self.concurrency))
        sem = asyncio.Semaphore(self.concurrency)
        now_iso = datetime.now(UTC).isoformat()

        async def check_one(name: str) -> CollisionResult:
            probe_tasks = [
                *(
                    self._probe_web_tld(name, tld, client, web_limiter, sem)
                    for tld in tlds
                ),
                self._probe_hf_org(name, client, api_limiter, sem, base_delay),
                self._probe_hf_models(
                    name,
                    client,
                    api_limiter,
                    sem,
                    base_delay,
                    hf_taken_downloads,
                    hf_taken_likes,
                ),
                self._probe_hf_spaces(
                    name,
                    client,
                    api_limiter,
                    sem,
                    base_delay,
                    hf_space_likes,
                ),
                self._probe_wikidata(name, client, api_limiter, sem, base_delay),
            ]
            outcomes = await asyncio.gather(*probe_tasks)

            checked_sources: list[str] = []
            hits: list[dict[str, Any]] = []
            errors: list[str] = []
            api_ok = 0

            for source, hit, err in outcomes:
                if err is None:
                    checked_sources.append(source)
                    if not source.startswith("web:"):
                        api_ok += 1
                else:
                    if source.startswith("web:"):
                        checked_sources.append(source)
                    errors.append(err)
                if hit is not None:
                    hits.append(hit)

            hits.sort(key=lambda h: 0 if h.get("severity") == "taken" else 1)

            if any(h.get("severity") == "taken" for h in hits):
                status = "taken"
                grade = "strong_collision"
            elif hits:
                status = "soft_collision"
                grade = "weak_collision"
            elif api_ok == 0 and errors:
                status = "error"
                grade = "error"
            else:
                status = "available"
                grade = "clear"

            evidence: dict[str, Any] = {
                "grade": grade,
                "checked_at": now_iso,
                "checked_sources": checked_sources,
                "hits": hits,
                "top_hit": hits[0] if hits else None,
            }
            if errors:
                evidence["errors"] = errors

            return CollisionResult(name, self.surface, status, evidence)

        return list(await asyncio.gather(*(check_one(n) for n in names)))
