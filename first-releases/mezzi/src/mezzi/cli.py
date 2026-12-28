"""Plan and run the steps of a workflow file."""

from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from graphlib import CycleError, TopologicalSorter
from pathlib import Path

from mezzi import __version__


def load_steps(path: Path) -> list[tuple[str, list[str]]]:
    """Return (name, command) pairs in an order that respects every `needs`."""
    raw = tomllib.loads(path.read_text(encoding="utf-8")).get("step", {})
    if not isinstance(raw, dict) or not raw:
        raise ValueError("no [step.<name>] tables")
    for name, step in raw.items():
        run = step.get("run")
        if (
            not isinstance(run, list)
            or not run
            or not all(isinstance(p, str) for p in run)
        ):
            raise ValueError(f"step {name!r}: run must be a list of strings")
        unknown = set(step.get("needs", [])) - set(raw)
        if unknown:
            raise ValueError(f"step {name!r}: unknown needs {sorted(unknown)}")
    order = TopologicalSorter(
        {name: step.get("needs", []) for name, step in raw.items()}
    )
    return [(name, raw[name]["run"]) for name in order.static_order()]


def run_steps(path: Path, steps: list[tuple[str, list[str]]]) -> int:
    """Run steps in order, record finished ones and stop at the first failure."""
    state = path.with_suffix(".state.json")
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    saved = json.loads(state.read_text(encoding="utf-8")) if state.is_file() else {}
    done = saved.get("done", []) if saved.get("workflow") == digest else []
    for name, command in steps:
        if name in done:
            print(f"skip {name}")
            continue
        print(f"run  {name}", flush=True)
        try:
            code = subprocess.run(command, check=False).returncode
        except OSError as exc:
            print(f"mezzi: {name}: {exc}", file=sys.stderr)
            code = 127
        if code:
            print(f"fail {name} (exit {code}); run again to resume here")
            return 1
        done = [*done, name]
        state.write_text(
            json.dumps({"workflow": digest, "done": done}), encoding="utf-8"
        )
    state.unlink(missing_ok=True)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the mezzi command line."""
    parser = argparse.ArgumentParser(
        prog="mezzi", description="Run steps in dependency order"
    )
    parser.add_argument("--version", action="version", version=f"mezzi {__version__}")
    parser.add_argument("command", choices=("plan", "run"))
    parser.add_argument("file", type=Path)
    args = parser.parse_args(argv)
    try:
        steps = load_steps(args.file)
    except (OSError, ValueError, CycleError) as exc:
        print(f"mezzi: {args.file}: {exc}", file=sys.stderr)
        return 2
    if args.command == "plan":
        print("\n".join(name for name, _ in steps))
        return 0
    return run_steps(args.file, steps)
