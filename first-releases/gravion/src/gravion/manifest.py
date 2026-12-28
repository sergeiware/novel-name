"""Gravion module manifest loader, JSON Schema validator, and entry-point discovery."""

from __future__ import annotations

import json
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from enum import IntEnum
from importlib import metadata, resources
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

MANIFEST_SCHEMA_VERSION = "1.1"
SUPPORTED_MANIFEST_MAJOR = 1
ENTRY_POINT_GROUP = "gravion.modules"


class ExitCode(IntEnum):
    OK = 0
    USAGE_ERROR = 2
    UNAVAILABLE = 3
    POLICY_REFUSAL = 4


class ManifestValidationError(ValueError):
    """Raised when a gravion module manifest violates the canonical schema."""

    def __init__(self, errors: list[str]) -> None:
        super().__init__("; ".join(errors))
        self.errors = tuple(errors)


@dataclass(frozen=True)
class CliInterface:
    command: str
    verbs: tuple[str, ...]
    supports_json: bool
    exit_codes: Mapping[str, str]
    version_flag: str = "--version"


@dataclass(frozen=True)
class McpInterface:
    enabled: bool
    transport: str
    tools: tuple[str, ...]
    entrypoint: str | None = None


@dataclass(frozen=True)
class ApiInterface:
    kind: str
    api_version: str
    entrypoint: str
    openapi_spec: str | None = None


@dataclass(frozen=True)
class SchemaInterface:
    schema_dialect: str
    event_envelope: str
    outputs: Mapping[str, str]


@dataclass(frozen=True)
class ModuleDependency:
    module: str
    interface: str
    version_range: str


@dataclass(frozen=True)
class ConfigSpec:
    schema: str
    overlay_points: tuple[str, ...] = ()


@dataclass(frozen=True)
class HealthSpec:
    command: tuple[str, ...]
    timeout_seconds: int = 15


@dataclass(frozen=True)
class EventsSpec:
    emits: tuple[str, ...] = ()
    consumes: tuple[str, ...] = ()


@dataclass(frozen=True)
class ModuleManifest:
    schema_version: str
    name: str
    version: str
    description: str
    cli: CliInterface
    mcp: McpInterface
    api: ApiInterface
    schemas: SchemaInterface
    owned_packages: tuple[str, ...] = ()
    supported_os: tuple[str, ...] = ()
    dependencies: tuple[ModuleDependency, ...] = ()
    config: ConfigSpec | None = None
    health: HealthSpec | None = None
    events: EventsSpec = EventsSpec()
    source_path: Path | None = None


def load_manifest_schema() -> dict[str, Any]:
    text = (
        resources.files("gravion.schemas")
        .joinpath("module-manifest.schema.json")
        .read_text(encoding="utf-8")
    )
    return json.loads(text)


def load_cloudevent_schema() -> dict[str, Any]:
    text = (
        resources.files("gravion.schemas")
        .joinpath("cloudevent-envelope.schema.json")
        .read_text(encoding="utf-8")
    )
    return json.loads(text)


def validate_manifest_dict(data: Mapping[str, Any]) -> list[str]:
    validator = Draft202012Validator(load_manifest_schema())
    errors = sorted(
        validator.iter_errors(dict(data)), key=lambda err: list(err.absolute_path)
    )
    formatted: list[str] = []
    for err in errors:
        path = ".".join(str(part) for part in err.absolute_path) or "<root>"
        formatted.append(f"{path}: {err.message}")
    if not formatted:
        mcp = data["interfaces"]["mcp"]
        if mcp["enabled"] and mcp["transport"] == "none":
            formatted.append(
                "interfaces.mcp.transport: enabled MCP server cannot use transport 'none'"
            )
        if mcp["enabled"] and not mcp.get("entrypoint"):
            formatted.append(
                "interfaces.mcp.entrypoint: required when interfaces.mcp.enabled is true"
            )
    return formatted


def validate_cloudevent(event: Mapping[str, Any]) -> list[str]:
    validator = Draft202012Validator(load_cloudevent_schema())
    errors = sorted(
        validator.iter_errors(dict(event)), key=lambda err: list(err.absolute_path)
    )
    return [
        f"{'.'.join(str(part) for part in err.absolute_path) or '<root>'}: {err.message}"
        for err in errors
    ]


def manifest_from_dict(
    data: Mapping[str, Any],
    *,
    source_path: Path | None = None,
) -> ModuleManifest:
    errors = validate_manifest_dict(data)
    if errors:
        raise ManifestValidationError(errors)
    ifaces = data["interfaces"]
    cli_raw = ifaces["cli"]
    mcp_raw = ifaces["mcp"]
    api_raw = ifaces["api"]
    schemas_raw = ifaces["schemas"]
    deps = tuple(
        ModuleDependency(
            module=dep["module"],
            interface=dep["interface"],
            version_range=dep["version_range"],
        )
        for dep in data.get("dependencies", ())
    )
    cfg_raw = data.get("config")
    config = (
        ConfigSpec(
            schema=cfg_raw["schema"],
            overlay_points=tuple(cfg_raw.get("overlay_points", ())),
        )
        if cfg_raw is not None
        else None
    )
    health_raw = data.get("health")
    health = (
        HealthSpec(
            command=tuple(health_raw["command"]),
            timeout_seconds=int(health_raw.get("timeout_seconds", 15)),
        )
        if health_raw is not None
        else None
    )
    events_raw = data.get("events") or {}
    events = EventsSpec(
        emits=tuple(events_raw.get("emits", ())),
        consumes=tuple(events_raw.get("consumes", ())),
    )
    return ModuleManifest(
        schema_version=data["schema_version"],
        name=data["name"],
        version=data["version"],
        description=data["description"],
        owned_packages=tuple(data.get("owned_packages", ())),
        supported_os=tuple(data.get("supported_os", ())),
        dependencies=deps,
        config=config,
        health=health,
        events=events,
        cli=CliInterface(
            command=cli_raw["command"],
            verbs=tuple(cli_raw["verbs"]),
            supports_json=cli_raw["supports_json"],
            exit_codes=dict(cli_raw["exit_codes"]),
            version_flag=cli_raw.get("version_flag", "--version"),
        ),
        mcp=McpInterface(
            enabled=mcp_raw["enabled"],
            transport=mcp_raw["transport"],
            tools=tuple(mcp_raw["tools"]),
            entrypoint=mcp_raw.get("entrypoint"),
        ),
        api=ApiInterface(
            kind=api_raw["kind"],
            api_version=api_raw["api_version"],
            entrypoint=api_raw["entrypoint"],
            openapi_spec=api_raw.get("openapi_spec"),
        ),
        schemas=SchemaInterface(
            schema_dialect=schemas_raw["schema_dialect"],
            event_envelope=schemas_raw["event_envelope"],
            outputs=dict(schemas_raw["outputs"]),
        ),
        source_path=source_path,
    )


def load_manifest(path: Path) -> ModuleManifest:
    raw_bytes = path.read_bytes()
    if path.suffix.lower() == ".toml":
        data = tomllib.loads(raw_bytes.decode("utf-8"))
    elif path.suffix.lower() == ".json":
        data = json.loads(raw_bytes.decode("utf-8"))
    else:
        raise ManifestValidationError([f"unsupported manifest suffix: {path.suffix}"])
    return manifest_from_dict(data, source_path=path)


def discover_installed_manifests() -> list[ModuleManifest]:
    found: list[ModuleManifest] = []
    for ep in metadata.entry_points(group=ENTRY_POINT_GROUP):
        provider = ep.load()
        raw = provider() if callable(provider) else provider
        if isinstance(raw, ModuleManifest):
            found.append(raw)
        elif isinstance(raw, Path):
            found.append(load_manifest(raw))
        elif isinstance(raw, Mapping):
            found.append(manifest_from_dict(raw))
        else:
            raise ManifestValidationError(
                [
                    f"entry point {ep.name!r} returned unsupported manifest "
                    f"object {type(raw).__name__}"
                ]
            )
    return sorted(found, key=lambda item: item.name)
