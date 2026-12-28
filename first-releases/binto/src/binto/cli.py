"""Check and probe an app registry."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from binto import __version__
from binto.registry import load_registry, probe_health


def main(argv: Sequence[str] | None = None) -> int:
    """Run the binto command line."""
    parser = argparse.ArgumentParser(
        prog="binto", description="Check your list of web apps"
    )
    parser.add_argument("--version", action="version", version=f"binto {__version__}")
    parser.add_argument("command", choices=("check", "health"))
    parser.add_argument("registry", type=Path, nargs="?", default=Path("apps.yaml"))
    args = parser.parse_args(argv)
    try:
        entries = load_registry(args.registry)
    except ValueError as exc:
        print(exc, file=sys.stderr)
        return 2
    if args.command == "check":
        print(f"{args.registry}: {len(entries)} apps, no errors")
        return 0
    states = [(entry, probe_health(entry)) for entry in entries]
    for entry, state in states:
        print(f"{state:9} {entry.path:20} {entry.title}")
    return 1 if any(state == "unhealthy" for _, state in states) else 0
