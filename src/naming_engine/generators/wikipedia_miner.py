"""Stage 1 multi-domain shotgun generator backed by the free Wikipedia MediaWiki API."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import httpx

from naming_engine import __version__
from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile

WIKIPEDIA_API = "https://en.wikipedia.org/w/api.php"
DEFAULT_DOMAINS = (
    "mythology",
    "history",
    "literature",
    "astronomy",
    "geology",
    "nature",
    "crafts",
)
_WORD_RE = re.compile(r"^[A-Za-z][A-Za-z-]{2,14}$")
_SKIP_WORDS = frozenset({"the", "and", "for", "with", "from", "list", "index", "history"})


def _extract_tokens(title: str) -> list[str]:
    clean = re.sub(r"\([^)]*\)", "", title).strip()
    parts = [p.strip() for p in re.split(r"[\s_,/:]+", clean) if p.strip()]
    tokens: list[str] = []
    if len(parts) == 1 and _WORD_RE.fullmatch(parts[0]):
        tokens.append(parts[0].lower())
    elif len(parts) == 2 and all(p.isalpha() for p in parts):
        joined = "".join(parts).lower()
        if 4 <= len(joined) <= 12:
            tokens.append(joined)
        for p in parts:
            if 3 <= len(p) <= 10 and p.lower() not in _SKIP_WORDS:
                tokens.append(p.lower())
    return tokens


class WikipediaDomainMiner:
    name = "wikipedia_miner"

    def __init__(self, *, api_url: str = WIKIPEDIA_API, timeout: float = 8.0) -> None:
        self.api_url = api_url
        self.timeout = timeout

    def generate(
        self,
        brief: dict[str, Any],
        profile: DomainProfile,
        budget: int,
    ) -> Iterator[CandidateSeed]:
        seeds = [str(s).strip() for s in (brief.get("seeds") or []) if str(s).strip()]
        domains = [
            str(d).strip()
            for d in (brief.get("domains") or DEFAULT_DOMAINS)
            if str(d).strip()
        ]
        queries: list[tuple[str, str]] = []
        for domain in domains[:6]:
            if seeds:
                queries.append((domain, f"{seeds[0]} {domain}"))
            queries.append((domain, domain))
        for seed in seeds[:5]:
            queries.append(("seed", seed))

        seen: set[str] = set()
        emitted = 0
        headers = {"User-Agent": f"novel-name/{__version__} (+https://github.com/sergeiware/novel-name)"}
        try:
            with httpx.Client(timeout=self.timeout, headers=headers) as client:
                for domain, query in queries:
                    if emitted >= budget:
                        return
                    try:
                        resp = client.get(
                            self.api_url,
                            params={
                                "action": "query",
                                "list": "search",
                                "srsearch": query,
                                "srlimit": 20,
                                "format": "json",
                            },
                        )
                        if resp.status_code != 200:
                            continue
                        hits = (resp.json() or {}).get("query", {}).get("search") or []
                    except Exception:
                        continue
                    for hit in hits:
                        title = str(hit.get("title") or "")
                        snippet = re.sub(r"<[^>]+>", "", str(hit.get("snippet") or ""))[:140]
                        for tok in _extract_tokens(title):
                            if tok in seen or tok in _SKIP_WORDS:
                                continue
                            seen.add(tok)
                            yield CandidateSeed(
                                name=tok,
                                generator_name=self.name,
                                generation_meta={
                                    "source": "wikipedia",
                                    "domain": domain,
                                    "query": query,
                                    "title": title,
                                    "meaning": snippet,
                                },
                            )
                            emitted += 1
                            if emitted >= budget:
                                return
        except Exception:
            return
