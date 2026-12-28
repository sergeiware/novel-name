"""Gravion CLI entry point adhering to the Gravion CLI interface standard."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path

from gravion import __version__
from gravion.contracts import run_module_contract_suite
from gravion.manifest import (
    ExitCode,
    ManifestValidationError,
    discover_installed_manifests,
    load_manifest,
    load_manifest_schema,
)


def _emit(payload: dict[str, object], *, as_json: bool, plain: str) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
    else:
        print(plain)


def _cmd_manifest_validate(path_str: str, *, as_json: bool) -> int:
    path = Path(path_str)
    if not path.is_file():
        payload = {
            "valid": False,
            "path": str(path),
            "errors": [f"file not found: {path}"],
        }
        _emit(payload, as_json=as_json, plain=f"INVALID {path}: file not found")
        return int(ExitCode.USAGE_ERROR)
    try:
        manifest = load_manifest(path)
    except (ManifestValidationError, ValueError, OSError) as exc:
        errors = (
            list(exc.errors) if isinstance(exc, ManifestValidationError) else [str(exc)]
        )
        payload = {"valid": False, "path": str(path), "errors": errors}
        _emit(payload, as_json=as_json, plain=f"INVALID {path}: {'; '.join(errors)}")
        return int(ExitCode.USAGE_ERROR)
    payload = {
        "valid": True,
        "path": str(path),
        "name": manifest.name,
        "version": manifest.version,
        "api_version": manifest.api.api_version,
        "cli_command": manifest.cli.command,
        "mcp_enabled": manifest.mcp.enabled,
    }
    _emit(payload, as_json=as_json, plain=f"VALID {manifest.name} {manifest.version}")
    return int(ExitCode.OK)


def _cmd_modules_list(*, as_json: bool) -> int:
    manifests = discover_installed_manifests()
    rows = [
        {
            "name": m.name,
            "version": m.version,
            "cli_command": m.cli.command,
            "api_version": m.api.api_version,
            "mcp_enabled": m.mcp.enabled,
        }
        for m in manifests
    ]
    plain = (
        "\n".join(f"{r['name']} {r['version']} ({r['cli_command']})" for r in rows)
        or "(no modules installed)"
    )
    _emit({"modules": rows, "count": len(rows)}, as_json=as_json, plain=plain)
    return int(ExitCode.OK)


def _cmd_contract_test(
    path_str: str,
    *,
    module_root: str | None,
    as_json: bool,
) -> int:
    report = run_module_contract_suite(
        Path(path_str),
        module_root=Path(module_root) if module_root else None,
    )
    lines = [
        f"[{'PASS' if c.passed else 'FAIL'}] {c.name}: {c.detail}"
        for c in report.checks
    ]
    _emit(report.as_dict(), as_json=as_json, plain="\n".join(lines))
    return int(ExitCode.OK) if report.passed else int(ExitCode.USAGE_ERROR)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gravion", description="Gravion modular agent harness shell"
    )
    parser.add_argument("--version", action="version", version=f"gravion {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    manifest_p = sub.add_parser(
        "manifest", help="Inspect and validate module manifests"
    )
    manifest_sub = manifest_p.add_subparsers(dest="manifest_command", required=True)

    val_p = manifest_sub.add_parser("validate", help="Validate a module manifest file")
    val_p.add_argument(
        "path", help="Path to gravion.module.toml or gravion.module.json"
    )
    val_p.add_argument(
        "--json", action="store_true", dest="as_json", help="Emit JSON output"
    )

    schema_p = manifest_sub.add_parser(
        "schema", help="Print the canonical module manifest JSON Schema"
    )
    schema_p.add_argument(
        "--json", action="store_true", dest="as_json", help="Emit JSON output"
    )

    mod_p = sub.add_parser("modules", help="Inspect installed gravion modules")
    mod_sub = mod_p.add_subparsers(dest="modules_command", required=True)
    list_p = mod_sub.add_parser(
        "list", help="List installed gravion.modules entry points"
    )
    list_p.add_argument(
        "--json", action="store_true", dest="as_json", help="Emit JSON output"
    )

    ct_p = sub.add_parser(
        "contract-test", help="Run the Gravion black-box contract test suite"
    )
    ct_p.add_argument("path", help="Path to gravion.module.toml or gravion.module.json")
    ct_p.add_argument(
        "--module-root", default=None, help="Module repository root directory"
    )
    ct_p.add_argument(
        "--json", action="store_true", dest="as_json", help="Emit JSON output"
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "manifest" and args.manifest_command == "validate":
        return _cmd_manifest_validate(args.path, as_json=args.as_json)
    if args.command == "manifest" and args.manifest_command == "schema":
        print(json.dumps(load_manifest_schema(), indent=2, sort_keys=True))
        return int(ExitCode.OK)
    if args.command == "modules" and args.modules_command == "list":
        return _cmd_modules_list(as_json=args.as_json)
    if args.command == "contract-test":
        return _cmd_contract_test(
            args.path, module_root=args.module_root, as_json=args.as_json
        )
    return int(ExitCode.USAGE_ERROR)


if __name__ == "__main__":
    sys.exit(main())
