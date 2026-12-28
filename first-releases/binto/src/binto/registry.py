"""Parsing and health probing for a binto ``apps.yaml`` registry."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import httpx
import yaml

AppKind = Literal["portal", "external"]
HealthStatus = Literal["healthy", "unhealthy", "unknown"]


@dataclass(frozen=True, slots=True)
class AppEntry:
    """One app entry from the portal registry."""

    id: str
    title: str
    path: str
    upstream: str
    kind: AppKind
    health: str | None = None


def _error(path: Path, message: str) -> ValueError:
    return ValueError(f"Invalid app registry {path}: {message}")


def _required_string(
    item: dict[object, object], field: str, *, source: Path, index: int
) -> str:
    value = item.get(field)
    if not isinstance(value, str) or not value:
        raise _error(source, f"entry {index} is missing required {field!r} string")
    return value


def _parse_entry(path: Path, index: int, item: object) -> tuple[AppEntry, bool]:
    if not isinstance(item, dict):
        raise _error(path, f"entry {index} must be a mapping")
    kind = item.get("kind")
    if kind not in ("portal", "external"):
        raise _error(path, f"entry {index} has unknown kind {kind!r}")
    health = item.get("health")
    if health is not None and (not isinstance(health, str) or not health):
        raise _error(path, f"entry {index} has invalid health value")
    if kind == "portal" and health is None:
        raise _error(
            path, f"entry {index} with kind 'portal' is missing required 'health'"
        )
    listed = item.get("listed", True)
    if not isinstance(listed, bool):
        raise _error(path, f"entry {index} has invalid listed value")
    names = {
        field: _required_string(item, field, source=path, index=index)
        for field in ("id", "title", "path", "upstream")
    }
    return AppEntry(**names, kind=kind, health=health), listed


def _refuse_duplicates(path: Path, field: str, values: list[str]) -> None:
    for value in values:
        if values.count(value) > 1:
            raise _error(path, f"duplicate {field} {value!r}")


def load_registry(path: Path) -> list[AppEntry]:
    """Parse and validate an ``apps.yaml`` file."""
    try:
        loaded = yaml.safe_load(path.read_text())
    except OSError as exc:
        raise _error(path, f"could not read file: {exc}") from exc
    except yaml.YAMLError as exc:
        raise _error(path, f"invalid YAML: {exc}") from exc
    if not isinstance(loaded, list):
        raise _error(path, "top-level value must be a list of app entries")
    parsed = [
        _parse_entry(path, index, item) for index, item in enumerate(loaded, start=1)
    ]
    entries = [entry for entry, _ in parsed]
    _refuse_duplicates(path, "id", [entry.id for entry in entries])
    _refuse_duplicates(path, "path", [entry.path for entry in entries])
    _refuse_duplicates(
        path, "title", [entry.title for entry, listed in parsed if listed]
    )
    return entries


def hidden_ids(path: Path) -> frozenset[str]:
    """Ids of entries marked ``listed: false``: proxied, never listed."""
    loaded = yaml.safe_load(path.read_text())
    return frozenset(item["id"] for item in loaded if item.get("listed", True) is False)


def probe_health(entry: AppEntry, *, timeout: float = 2.0) -> HealthStatus:
    """Return the current upstream health classification for an app entry."""
    if entry.kind == "external" and entry.health is None:
        return "unknown"
    if entry.health is None:
        return "unknown"
    try:
        health_url = f"{entry.upstream.rstrip('/')}/{entry.health.lstrip('/')}"
        response = httpx.get(health_url, timeout=timeout)
    except httpx.HTTPError:
        return "unhealthy"
    return "healthy" if response.is_success else "unhealthy"
