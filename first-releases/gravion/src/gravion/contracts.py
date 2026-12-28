"""Reusable black-box contract test suite for any Gravion module."""

from __future__ import annotations

import ast
import importlib
import json
import shutil
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from jsonschema import Draft202012Validator

from gravion.manifest import ManifestValidationError, ModuleManifest, load_manifest

FORBIDDEN_INTERNAL_IMPORTS: frozenset[str] = frozenset()


@dataclass(frozen=True)
class ContractCheck:
    name: str
    passed: bool
    detail: str


@dataclass(frozen=True)
class ContractReport:
    module_name: str
    manifest_path: str
    checks: tuple[ContractCheck, ...]

    @property
    def passed(self) -> bool:
        return all(check.passed for check in self.checks)

    def as_dict(self) -> dict[str, object]:
        return {
            "module_name": self.module_name,
            "manifest_path": self.manifest_path,
            "passed": self.passed,
            "checks": [
                {"name": c.name, "passed": c.passed, "detail": c.detail}
                for c in self.checks
            ],
        }


def _resolve_entrypoint(entrypoint: str) -> tuple[bool, str]:
    module_name, sep, attr_name = entrypoint.partition(":")
    if not sep or not module_name or not attr_name:
        return False, f"entrypoint must be module:symbol, got {entrypoint!r}"
    try:
        mod = importlib.import_module(module_name)
    except Exception as exc:
        return False, f"cannot import {module_name!r}: {exc}"
    if not hasattr(mod, attr_name):
        return False, f"{module_name!r} has no attribute {attr_name!r}"
    return True, f"resolved {entrypoint}"


def _check_cli(
    manifest: ModuleManifest, *, cli_argv: Sequence[str] | None = None
) -> ContractCheck:
    cmd = list(cli_argv) if cli_argv is not None else [manifest.cli.command]
    if cli_argv is None and shutil.which(manifest.cli.command) is None:
        return ContractCheck(
            "cli", False, f"command {manifest.cli.command!r} not found on PATH"
        )
    proc = subprocess.run(
        [*cmd, "--help"],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    if proc.returncode != 0:
        return ContractCheck(
            "cli", False, f"--help exited {proc.returncode}: {proc.stderr.strip()}"
        )
    if not manifest.cli.supports_json:
        return ContractCheck("cli", False, "manifest must declare supports_json = true")
    return ContractCheck("cli", True, f"{manifest.cli.command} --help exited 0")


def _check_mcp(manifest: ModuleManifest) -> ContractCheck:
    if not manifest.mcp.enabled:
        if manifest.mcp.transport != "none" or manifest.mcp.tools:
            return ContractCheck(
                "mcp", False, "disabled MCP must use transport='none' and empty tools"
            )
        return ContractCheck("mcp", True, "mcp disabled cleanly")
    if not manifest.mcp.entrypoint:
        return ContractCheck("mcp", False, "enabled MCP requires entrypoint")
    ok, detail = _resolve_entrypoint(manifest.mcp.entrypoint)
    if not ok:
        return ContractCheck("mcp", False, detail)
    if not manifest.mcp.tools:
        return ContractCheck("mcp", False, "enabled MCP must declare at least one tool")
    return ContractCheck(
        "mcp", True, f"mcp {manifest.mcp.transport} ({len(manifest.mcp.tools)} tools)"
    )


def _check_api(manifest: ModuleManifest, *, module_root: Path) -> ContractCheck:
    if manifest.api.kind == "python-protocol":
        ok, detail = _resolve_entrypoint(manifest.api.entrypoint)
        return ContractCheck("api", ok, detail)
    if manifest.api.kind == "openapi-3.1":
        spec_rel = manifest.api.openapi_spec or manifest.api.entrypoint
        spec_path = module_root / spec_rel
        if not spec_path.is_file():
            return ContractCheck("api", False, f"OpenAPI spec not found: {spec_path}")
        return ContractCheck("api", True, f"OpenAPI spec present: {spec_rel}")
    return ContractCheck(
        "api", True, f"api kind={manifest.api.kind} v{manifest.api.api_version}"
    )


def _check_output_schemas(
    manifest: ModuleManifest, *, module_root: Path
) -> ContractCheck:
    for name, rel_path in manifest.schemas.outputs.items():
        schema_path = module_root / rel_path
        if not schema_path.is_file():
            return ContractCheck(
                "output_schemas",
                False,
                f"output schema {name!r} missing: {schema_path}",
            )
        try:
            schema = json.loads(schema_path.read_text(encoding="utf-8"))
            Draft202012Validator.check_schema(schema)
        except Exception as exc:
            return ContractCheck(
                "output_schemas", False, f"invalid schema {name!r}: {exc}"
            )
    return ContractCheck(
        "output_schemas",
        True,
        f"validated {len(manifest.schemas.outputs)} output schema(s) against Draft 2020-12",
    )


def _check_config(manifest: ModuleManifest, *, module_root: Path) -> ContractCheck:
    if manifest.config is None:
        return ContractCheck("config", True, "no config schema declared")
    schema_path = module_root / manifest.config.schema
    if not schema_path.is_file():
        return ContractCheck("config", False, f"config schema missing: {schema_path}")
    try:
        schema = json.loads(schema_path.read_text(encoding="utf-8"))
        Draft202012Validator.check_schema(schema)
    except Exception as exc:
        return ContractCheck("config", False, f"invalid config schema: {exc}")
    count = len(manifest.config.overlay_points)
    return ContractCheck(
        "config",
        True,
        f"config schema valid ({count} overlay point(s))",
    )


def _check_health(manifest: ModuleManifest) -> ContractCheck:
    if manifest.health is None:
        return ContractCheck("health", True, "no health command declared")
    cmd = list(manifest.health.command)
    if not Path(cmd[0]).is_file() and shutil.which(cmd[0]) is None:
        return ContractCheck(
            "health", False, f"health command {cmd[0]!r} not found on PATH"
        )
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            check=False,
            timeout=manifest.health.timeout_seconds,
        )
    except subprocess.TimeoutExpired:
        return ContractCheck(
            "health",
            False,
            f"health command timed out after {manifest.health.timeout_seconds}s",
        )
    if proc.returncode != 0:
        return ContractCheck(
            "health",
            False,
            f"health command exited {proc.returncode}: {proc.stderr.strip()}",
        )
    return ContractCheck("health", True, f"health command {cmd[0]} exited 0")


def _check_import_boundaries(
    manifest: ModuleManifest,
    *,
    module_root: Path,
    forbidden_roots: frozenset[str] = FORBIDDEN_INTERNAL_IMPORTS,
) -> ContractCheck:
    src_dir = module_root / "src"
    if not src_dir.is_dir():
        return ContractCheck("import_boundaries", True, "no src/ directory to scan")
    owned = set(manifest.owned_packages)
    violations: list[str] = []
    for py_file in sorted(src_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            roots: list[str] = []
            if isinstance(node, ast.Import):
                roots = [alias.name.split(".", 1)[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                roots = [node.module.split(".", 1)[0]]
            for root in roots:
                if root in forbidden_roots and root not in owned:
                    rel = py_file.relative_to(module_root)
                    violations.append(f"{rel} imports forbidden internal root {root!r}")
    if violations:
        return ContractCheck("import_boundaries", False, "; ".join(violations))
    return ContractCheck(
        "import_boundaries", True, "zero forbidden cross-module internal imports"
    )


def run_module_contract_suite(
    manifest_path: Path,
    *,
    module_root: Path | None = None,
    cli_argv: Sequence[str] | None = None,
    forbidden_roots: frozenset[str] = FORBIDDEN_INTERNAL_IMPORTS,
) -> ContractReport:
    """Run all Gravion black-box contract checks against a module manifest."""
    root = module_root if module_root is not None else manifest_path.parent
    try:
        manifest = load_manifest(manifest_path)
    except (ManifestValidationError, OSError, ValueError) as exc:
        return ContractReport(
            module_name=manifest_path.stem,
            manifest_path=str(manifest_path),
            checks=(ContractCheck("manifest", False, str(exc)),),
        )
    checks = (
        ContractCheck("manifest", True, f"valid {manifest.name} {manifest.version}"),
        _check_cli(manifest, cli_argv=cli_argv),
        _check_mcp(manifest),
        _check_api(manifest, module_root=root),
        _check_output_schemas(manifest, module_root=root),
        _check_config(manifest, module_root=root),
        _check_health(manifest),
        _check_import_boundaries(
            manifest, module_root=root, forbidden_roots=forbidden_roots
        ),
    )
    return ContractReport(
        module_name=manifest.name,
        manifest_path=str(manifest_path),
        checks=checks,
    )
