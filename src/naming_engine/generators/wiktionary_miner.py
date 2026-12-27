"""Stage 1 etymology & craft-term generator backed by the free Wiktionary API."""

from __future__ import annotations

import re
from collections.abc import Iterator
from typing import Any

import httpx

from naming_engine import __version__
from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile

WIKTIONARY_API = "https://en.wiktionary.org/w/api.php"
_SINGLE_WORD_RE = re.compile(r"^[a-z]{3,11}$")


class WiktionaryEtymologyMiner:
    name = "wiktionary_miner"

    def __init__(self, *, api_url: str = WIKTIONARY_API, timeout: float = 8.0) -> None:
        self.api_url = api_url
        self.timeout = timeout

    def generate(
        self,
        brief: dict[str, Any],
        profile: DomainProfile,
        budget: int,
    ) -> Iterator[CandidateSeed]:
        seeds = [str(s).strip() for s in (brief.get("seeds") or []) if str(s).strip()]
        if not seeds:
            return
        seen: set[str] = set()
        emitted = 0
        headers = {
            "User-Agent": f"novel-name/{__version__} (+https://github.com/sergeiware/novel-name)"
        }
        try:
            with httpx.Client(timeout=self.timeout, headers=headers) as client:
                for seed in seeds[:8]:
                    if emitted >= budget:
                        return
                    try:
                        resp = client.get(
                            self.api_url,
                            params={
                                "action": "query",
                                "list": "search",
                                "srsearch": seed,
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
                        title = str(hit.get("title") or "").strip().lower()
                        if not _SINGLE_WORD_RE.fullmatch(title) or title in seen:
                            continue
                        seen.add(title)
                        snippet = re.sub(r"<[^>]+>", "", str(hit.get("snippet") or ""))[:140]
                        yield CandidateSeed(
                            name=title,
                            generator_name=self.name,
                            generation_meta={
                                "source": "wiktionary",
                                "domain": "etymology",
                                "seed": seed,
                                "meaning": snippet,
                                "relevance": 0.25,
                            },
                        )
                        emitted += 1
                        if emitted >= budget:
                            return
        except Exception:
            return
