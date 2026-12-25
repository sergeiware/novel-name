"""Free Datamuse semantic, trigger, synonym, and phonetic expander generator."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import httpx

from naming_engine.models import CandidateSeed
from naming_engine.profiles import DomainProfile

DATAMUSE_URL = "https://api.datamuse.com/words"


class DatamuseExpander:
    """Expands seed concepts via the free Datamuse API (ml, rel_trg, rel_syn, sl)."""

    name = "datamuse_expander"

    def __init__(self, *, timeout: float = 10.0) -> None:
        self.timeout = timeout

    def generate(
        self,
        brief: dict[str, Any],
        profile: DomainProfile,
        budget: int,
    ) -> Iterator[CandidateSeed]:
        seeds = [str(s).strip().lower() for s in (brief.get("seeds") or []) if str(s).strip()]
        if not seeds or budget <= 0:
            return
        max_per_query = int(brief.get("datamuse_max_per_query", 60))
        relations = ("ml", "rel_trg", "rel_syn")
        emitted: set[str] = set()
        produced = 0

        try:
            with httpx.Client(timeout=self.timeout) as client:
                for rel in relations:
                    for seed in seeds:
                        if produced >= budget:
                            return
                        try:
                            resp = client.get(
                                DATAMUSE_URL,
                                params={rel: seed, "max": max_per_query},
                            )
                            if resp.status_code != 200:
                                continue
                            rows = resp.json() or []
                        except Exception:
                            continue
                        for rank, row in enumerate(rows):
                            raw = str(row.get("word") or "").strip().lower()
                            if not raw or not raw.isalpha() or not raw.isascii():
                                continue
                            if raw in emitted:
                                continue
                            emitted.add(raw)
                            produced += 1
                            yield CandidateSeed(
                                name=raw,
                                generator_name=self.name,
                                generation_meta={
                                    "seed": seed,
                                    "relation": rel,
                                    "score": row.get("score"),
                                    "relevance": round(0.8 - 0.6 * rank / len(rows), 3),
                                },
                            )
                            if produced >= budget:
                                return
        except Exception:
            return
