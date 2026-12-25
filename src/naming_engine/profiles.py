"""Declarative YAML domain profile loader."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

PROFILES_DIR = Path(__file__).resolve().parent / "profiles_data"


@dataclass(frozen=True)
class DomainProfile:
    name: str
    description: str
    generators: list[str]
    prefilter: dict[str, Any] = field(default_factory=dict)
    verification: dict[str, Any] = field(default_factory=dict)
    scoring: dict[str, Any] = field(default_factory=dict)
    ranking: dict[str, Any] = field(default_factory=dict)
    dictation: dict[str, Any] = field(default_factory=dict)


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def available_profiles() -> list[str]:
    return sorted(p.stem for p in PROFILES_DIR.glob("*.yaml"))


def load_profile(
    profile_name_or_path: str,
    *,
    overrides: dict[str, Any] | None = None,
) -> DomainProfile:
    candidate_path = Path(profile_name_or_path)
    if candidate_path.is_file():
        source = candidate_path
    else:
        source = PROFILES_DIR / f"{profile_name_or_path}.yaml"
        if not source.is_file():
            known = ", ".join(available_profiles())
            raise FileNotFoundError(
                f"Unknown domain profile {profile_name_or_path!r}. Available: {known}"
            )
    raw = yaml.safe_load(source.read_text(encoding="utf-8")) or {}
    if not isinstance(raw, dict):
        raise ValueError(f"Profile {source} must contain a YAML mapping")
    if overrides:
        raw = _deep_merge(raw, overrides)
    return DomainProfile(
        name=str(raw.get("name") or source.stem),
        description=str(raw.get("description") or ""),
        generators=list(raw.get("generators") or []),
        prefilter=dict(raw.get("prefilter") or {}),
        verification=dict(raw.get("verification") or {}),
        scoring=dict(raw.get("scoring") or {}),
        ranking=dict(raw.get("ranking") or {}),
        dictation=dict(raw.get("dictation") or {}),
    )


RIFF_OPERATIONS_FILE = Path(__file__).resolve().parent / "riff_operations.yaml"

RANKING_CHECKS = (
    "Name the ordinary version of the name for this brief in a few words, "
    "then say what the candidate changes.",
    "Could this name fit any other project by swapping the nouns? "
    "If so, tie it to something particular to this brief.",
    "Never invent a history, a meaning or evidence for a name.",
)


def load_riff_operations() -> dict[str, Any]:
    return yaml.safe_load(RIFF_OPERATIONS_FILE.read_text(encoding="utf-8"))


def ranking_lens() -> dict[str, Any]:
    data = load_riff_operations()
    return {
        "source": data["source"]["notice"],
        "checks": list(RANKING_CHECKS),
        "operations": data["operations"],
    }
