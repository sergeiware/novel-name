"""Print a task board from a Beads JSONL export."""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from magist import __version__

COLUMNS = ("in_progress", "open", "blocked", "closed")


def read_issues(lines: Iterable[str]) -> list[dict[str, Any]]:
    """Read one issue per line and leave out records without an id."""
    rows = [json.loads(line) for line in lines if line.strip()]
    return [row for row in rows if isinstance(row, dict) and row.get("id")]


def render(issues: Iterable[dict[str, Any]], *, limit: int, show_closed: bool) -> str:
    """Group issues by status, most urgent first."""
    groups: dict[str, list[dict[str, Any]]] = {}
    for issue in issues:
        groups.setdefault(str(issue.get("status", "open")), []).append(issue)
    names = [name for name in COLUMNS if name in groups]
    names += sorted(set(groups) - set(COLUMNS))
    out: list[str] = []
    for name in names:
        if name == "closed" and not show_closed:
            continue
        rows = sorted(
            groups[name], key=lambda row: (row.get("priority", 9), str(row["id"]))
        )
        out.append(f"{name.replace('_', ' ')} ({len(rows)})")
        for row in rows[:limit]:
            owner = f"  @{row['assignee']}" if row.get("assignee") else ""
            out.append(
                f"  P{row.get('priority', '?')} {row['id']}  {row.get('title', '')}{owner}"
            )
        if len(rows) > limit:
            out.append(f"  and {len(rows) - limit} more")
    return "\n".join(out) or "no issues"


def main(argv: Sequence[str] | None = None) -> int:
    """Run the magist command line."""
    parser = argparse.ArgumentParser(
        prog="magist", description="Beads issues as a board"
    )
    parser.add_argument("--version", action="version", version=f"magist {__version__}")
    parser.add_argument(
        "file", type=Path, nargs="?", default=Path(".beads/issues.jsonl")
    )
    parser.add_argument("--limit", type=int, default=20, help="rows per status")
    parser.add_argument("--closed", action="store_true", help="also show closed issues")
    args = parser.parse_args(argv)
    try:
        issues = read_issues(args.file.read_text(encoding="utf-8").splitlines())
    except (OSError, ValueError) as exc:
        print(f"magist: cannot read {args.file}: {exc}", file=sys.stderr)
        return 2
    print(render(issues, limit=args.limit, show_closed=args.closed))
    return 0
