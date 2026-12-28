"""Daily-cached local full registry index snapshots for O(1) bulk pre-filtering.

Supports:
- PyPI PEP 503 /simple/ full index (never /pypi/{name}/json, which hides empty projects)
- crates.io full crate name index (via blobless shallow clone of rust-lang/crates.io-index)
- Homebrew formulae + casks JSON index
- Current-English word frequency table (50k corpus) for the non-archaic gate
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

PYPI_SIMPLE_INDEX_URL = "https://pypi.org/simple/"
HOMEBREW_FORMULA_URL = "https://formulae.brew.sh/api/formula.json"
HOMEBREW_CASK_URL = "https://formulae.brew.sh/api/cask.json"
CRATES_INDEX_GIT_URL = "https://github.com/rust-lang/crates.io-index.git"
EN_FREQ_50K_URL = (
    "https://raw.githubusercontent.com/hermitdave/FrequencyWords/master/content/2018/en/en_50k.txt"
)

DAILY_TTL_SECONDS = 24 * 3600
FREQ_TTL_SECONDS = 30 * 24 * 3600
_PEP503_RE = re.compile(r"[-_.]+")
_CRATES_NORM_RE = re.compile(r"[-_]+")


def normalize_pep503(name: str) -> str:
    return _PEP503_RE.sub("-", name.strip()).lower()


def normalize_crate(name: str) -> str:
    return _CRATES_NORM_RE.sub("-", name.strip()).lower()


def default_cache_dir(cache_dir: Path | None = None) -> Path:
    if cache_dir is not None:
        return cache_dir
    xdg = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(xdg) / "novel-name"


def pypi_cache_file(cache_dir: Path | None = None) -> Path:
    return default_cache_dir(cache_dir) / "pypi-simple-index.txt"


def crates_cache_file(cache_dir: Path | None = None) -> Path:
    return default_cache_dir(cache_dir) / "crates-index.txt"


def homebrew_cache_file(cache_dir: Path | None = None) -> Path:
    return default_cache_dir(cache_dir) / "homebrew-index.json"


def frequency_cache_file(cache_dir: Path | None = None) -> Path:
    return default_cache_dir(cache_dir) / "en-freq-50k.txt"


def _is_fresh(path: Path, ttl_seconds: int) -> bool:
    if not path.is_file():
        return False
    return (time.time() - path.stat().st_mtime) < ttl_seconds


def load_cached_pypi(
    cache_dir: Path | None = None, *, ttl_seconds: int = DAILY_TTL_SECONDS
) -> frozenset[str] | None:
    path = pypi_cache_file(cache_dir)
    if not _is_fresh(path, ttl_seconds):
        return None
    return frozenset(line for line in path.read_text(encoding="utf-8").splitlines() if line)


def load_cached_crates(
    cache_dir: Path | None = None, *, ttl_seconds: int = DAILY_TTL_SECONDS
) -> frozenset[str] | None:
    path = crates_cache_file(cache_dir)
    if not _is_fresh(path, ttl_seconds):
        return None
    return frozenset(line for line in path.read_text(encoding="utf-8").splitlines() if line)


def load_cached_homebrew(
    cache_dir: Path | None = None, *, ttl_seconds: int = DAILY_TTL_SECONDS
) -> tuple[frozenset[str], frozenset[str]] | None:
    path = homebrew_cache_file(cache_dir)
    if not _is_fresh(path, ttl_seconds):
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError:
        return None
    return (
        frozenset(str(x).lower() for x in (data.get("formulae") or [])),
        frozenset(str(x).lower() for x in (data.get("casks") or [])),
    )


def load_cached_frequency(
    cache_dir: Path | None = None, *, ttl_seconds: int = FREQ_TTL_SECONDS
) -> dict[str, int] | None:
    path = frequency_cache_file(cache_dir)
    if not _is_fresh(path, ttl_seconds):
        return None
    ranks: dict[str, int] = {}
    for rank, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        parts = line.strip().split()
        if not parts:
            continue
        word = parts[0].lower()
        if word.isalpha() and word.isascii() and word not in ranks:
            ranks[word] = rank
    return ranks or None


def write_pypi_snapshot(names: set[str] | frozenset[str], cache_dir: Path | None = None) -> Path:
    path = pypi_cache_file(cache_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = sorted({normalize_pep503(n) for n in names if n.strip()})
    path.write_text("\n".join(normalized) + ("\n" if normalized else ""), encoding="utf-8")
    return path


def write_crates_snapshot(names: set[str] | frozenset[str], cache_dir: Path | None = None) -> Path:
    path = crates_cache_file(cache_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = sorted({normalize_crate(n) for n in names if n.strip()})
    path.write_text("\n".join(normalized) + ("\n" if normalized else ""), encoding="utf-8")
    return path


def write_homebrew_snapshot(
    formulae: set[str] | frozenset[str],
    casks: set[str] | frozenset[str],
    cache_dir: Path | None = None,
) -> Path:
    path = homebrew_cache_file(cache_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "formulae": sorted({f.strip().lower() for f in formulae if f.strip()}),
        "casks": sorted({c.strip().lower() for c in casks if c.strip()}),
    }
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


async def refresh_pypi_snapshot(
    client: httpx.AsyncClient,
    *,
    cache_dir: Path | None = None,
    force: bool = False,
) -> frozenset[str] | None:
    if not force:
        cached = load_cached_pypi(cache_dir)
        if cached is not None:
            return cached
    try:
        resp = await client.get(
            PYPI_SIMPLE_INDEX_URL,
            headers={"Accept": "application/vnd.pypi.simple.v1+json"},
        )
    except Exception:
        return None
    if resp.status_code != 200:
        return None
    try:
        projects = (resp.json() or {}).get("projects") or []
    except ValueError:
        return None
    if not projects:
        return None
    names = frozenset(
        normalize_pep503(str(item["name"]))
        for item in projects
        if isinstance(item, dict) and item.get("name")
    )
    write_pypi_snapshot(names, cache_dir)
    return names


async def refresh_homebrew_snapshot(
    client: httpx.AsyncClient,
    *,
    cache_dir: Path | None = None,
    force: bool = False,
) -> tuple[frozenset[str], frozenset[str]] | None:
    if not force:
        cached = load_cached_homebrew(cache_dir)
        if cached is not None:
            return cached
    try:
        f_resp = await client.get(HOMEBREW_FORMULA_URL)
        c_resp = await client.get(HOMEBREW_CASK_URL)
    except Exception:
        return None
    if f_resp.status_code != 200 or c_resp.status_code != 200:
        return None
    try:
        formulae = frozenset(
            str(item.get("name", "")).lower() for item in (f_resp.json() or []) if item.get("name")
        )
        casks = frozenset(
            str(item.get("token", "")).lower()
            for item in (c_resp.json() or [])
            if item.get("token")
        )
    except ValueError:
        return None
    write_homebrew_snapshot(formulae, casks, cache_dir)
    return formulae, casks


def refresh_crates_snapshot(
    *,
    cache_dir: Path | None = None,
    force: bool = False,
    git_url: str = CRATES_INDEX_GIT_URL,
    timeout: int = 120,
) -> frozenset[str] | None:
    """Populate crates-index.txt via a blobless shallow clone of crates.io-index."""
    if not force:
        cached = load_cached_crates(cache_dir)
        if cached is not None:
            return cached
    with tempfile.TemporaryDirectory(prefix="novel-name-crates-index-") as tmp:
        bare = Path(tmp) / "index.git"
        try:
            clone = subprocess.run(
                [
                    "git",
                    "clone",
                    "--bare",
                    "--depth",
                    "1",
                    "--filter=blob:none",
                    git_url,
                    str(bare),
                ],
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
            )
            if clone.returncode != 0:
                return None
            ls_tree = subprocess.run(
                ["git", "-C", str(bare), "ls-tree", "-r", "--name-only", "HEAD"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            if ls_tree.returncode != 0:
                return None
        except (OSError, subprocess.TimeoutExpired):
            return None
        names: set[str] = set()
        for rel in ls_tree.stdout.splitlines():
            rel = rel.strip()
            if not rel or rel == "config.json" or rel.startswith("."):
                continue
            leaf = rel.rsplit("/", 1)[-1]
            if leaf:
                names.add(normalize_crate(leaf))
        if not names:
            return None
        frozen = frozenset(names)
        write_crates_snapshot(frozen, cache_dir)
        return frozen


async def refresh_frequency_snapshot(
    client: httpx.AsyncClient,
    *,
    cache_dir: Path | None = None,
    force: bool = False,
) -> dict[str, int] | None:
    if not force:
        cached = load_cached_frequency(cache_dir)
        if cached is not None:
            return cached
    try:
        resp = await client.get(EN_FREQ_50K_URL)
    except Exception:
        return None
    if resp.status_code != 200 or not resp.text.strip():
        return None
    path = frequency_cache_file(cache_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(resp.text, encoding="utf-8")
    return load_cached_frequency(cache_dir)


@dataclass(frozen=True)
class LocalRegistrySnapshots:
    pypi: frozenset[str] | None = None
    crates: frozenset[str] | None = None
    homebrew_formulae: frozenset[str] | None = None
    homebrew_casks: frozenset[str] | None = None

    @classmethod
    def load(cls, cache_dir: Path | None = None) -> LocalRegistrySnapshots:
        hb = load_cached_homebrew(cache_dir)
        return cls(
            pypi=load_cached_pypi(cache_dir),
            crates=load_cached_crates(cache_dir),
            homebrew_formulae=hb[0] if hb is not None else None,
            homebrew_casks=hb[1] if hb is not None else None,
        )

    def taken_surfaces(self, name: str) -> list[str]:
        """Return which locally cached registries already claim *name* (O(1) lookup)."""
        hits: list[str] = []
        if self.pypi is not None and normalize_pep503(name) in self.pypi:
            hits.append("pypi")
        if self.crates is not None and normalize_crate(name) in self.crates:
            hits.append("crates")
        low = name.strip().lower()
        if (self.homebrew_formulae is not None and low in self.homebrew_formulae) or (
            self.homebrew_casks is not None and low in self.homebrew_casks
        ):
            hits.append("homebrew")
        return hits

    def summary(self) -> dict[str, Any]:
        return {
            "pypi_count": len(self.pypi) if self.pypi is not None else None,
            "crates_count": len(self.crates) if self.crates is not None else None,
            "homebrew_formulae_count": (
                len(self.homebrew_formulae) if self.homebrew_formulae is not None else None
            ),
            "homebrew_casks_count": (
                len(self.homebrew_casks) if self.homebrew_casks is not None else None
            ),
        }
