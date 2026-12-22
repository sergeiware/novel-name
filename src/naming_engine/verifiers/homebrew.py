"""Homebrew formula & cask availability verifier with local JSON index cache."""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import httpx

from naming_engine.models import CollisionResult
from naming_engine.verifiers import request_with_backoff

FORMULA_URL = "https://formulae.brew.sh/api/formula.json"
CASK_URL = "https://formulae.brew.sh/api/cask.json"
INDEX_TTL_SECONDS = 7 * 86400


class HomebrewVerifier:
    surface = "homebrew"
    default_ttl_days = 7

    def __init__(self, *, cache_dir: Path | None = None) -> None:
        if cache_dir is None:
            xdg = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
            cache_dir = Path(xdg) / "naming-engine"
        self.cache_dir = cache_dir
        self._mem_index: tuple[set[str], set[str]] | None = None

    async def _load_index(
        self, client: httpx.AsyncClient, config: dict[str, Any]
    ) -> tuple[set[str], set[str]]:
        if self._mem_index is not None:
            return self._mem_index
        cache_file = self.cache_dir / "homebrew-index.json"
        if cache_file.is_file():
            age = time.time() - cache_file.stat().st_mtime
            if age < INDEX_TTL_SECONDS:
                data = json.loads(cache_file.read_text(encoding="utf-8"))
                self._mem_index = (set(data.get("formulae", [])), set(data.get("casks", [])))
                return self._mem_index

        base_delay = float(config.get("retry_base_delay", 0.5))
        f_resp = await request_with_backoff(client, "GET", FORMULA_URL, base_delay=base_delay)
        c_resp = await request_with_backoff(client, "GET", CASK_URL, base_delay=base_delay)
        if f_resp.status_code != 200 or c_resp.status_code != 200:
            raise RuntimeError(
                f"Homebrew API error: formula={f_resp.status_code} cask={c_resp.status_code}"
            )
        formulae = {
            str(item.get("name", "")).lower() for item in (f_resp.json() or []) if item.get("name")
        }
        casks = {
            str(item.get("token", "")).lower()
            for item in (c_resp.json() or [])
            if item.get("token")
        }
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        cache_file.write_text(
            json.dumps({"formulae": sorted(formulae), "casks": sorted(casks)}),
            encoding="utf-8",
        )
        self._mem_index = (formulae, casks)
        return self._mem_index

    async def check_batch(
        self,
        names: list[str],
        client: httpx.AsyncClient,
        config: dict[str, Any],
    ) -> list[CollisionResult]:
        try:
            formulae, casks = await self._load_index(client, config)
        except Exception as exc:
            return [
                CollisionResult(name, self.surface, "error", {"error": str(exc)}) for name in names
            ]
        results: list[CollisionResult] = []
        for name in names:
            in_formula = name in formulae
            in_cask = name in casks
            if in_formula or in_cask:
                results.append(
                    CollisionResult(
                        name,
                        self.surface,
                        "taken",
                        {"formula": in_formula, "cask": in_cask},
                    )
                )
            else:
                results.append(
                    CollisionResult(
                        name, self.surface, "available", {"formula": False, "cask": False}
                    )
                )
        return results
