"""Markdown Naming Review Doc round-trip exporter/importer and transcript ingestion."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from naming_engine.models import REVIEW_VERDICTS
from naming_engine.profiles import DomainProfile, load_profile
from naming_engine.ranking import evaluate_registry_gate
from naming_engine.storage.adapter import StorageAdapter

_VERDICT_SET = frozenset(REVIEW_VERDICTS)

_SURFACE_HEADERS: dict[str, str] = {
    "pypi": "PyPI",
    "crates": "crates.io",
    "npm": "npm",
    "homebrew": "Brew",
    "github": "GitHub (graded)",
    "domain_com": ".com",
    "domain_ai": ".ai",
    "domain_io": ".io",
    "domain_dev": ".dev",
    "domain_org": ".org",
    "steam": "Steam",
    "itch": "itch.io",
}
_DEFAULT_SURFACES = ("pypi", "npm", "homebrew", "github")


def dictation_label(result: dict[str, Any]) -> str:
    status = result["status"].replace("_", " ")
    return f"{status} {result['heard']}/{result['total']}" if "total" in result else status


def _format_github_cell(info: dict[str, Any] | None) -> str:
    if not info:
        return "-"
    status = info.get("status", "?")
    ev = info.get("evidence") or {}
    hits = ev.get("exact_hits") or []
    if not hits:
        return "CLEAR (0 exact)" if status == "available" else str(status)
    top = hits[0]
    parts = [f"{top.get('stars', 0)}★"]
    if top.get("archived"):
        parts.append("archived")
    if top.get("pushed_at"):
        parts.append(str(top["pushed_at"]))
    prefix = "weak" if status in ("available", "soft_collision") else "taken"
    return f"{prefix} ({', '.join(parts)})"


def _resolve_profile(
    project: dict[str, Any], profile: DomainProfile | None
) -> DomainProfile | None:
    if profile is not None:
        return profile
    profile_name = project.get("domain_profile")
    if not profile_name:
        return None
    try:
        brief = project.get("brief_json") or {}
        return load_profile(str(profile_name), overrides=brief.get("profile_overrides"))
    except (FileNotFoundError, ValueError):
        return None


def _table_surfaces(profile: DomainProfile | None) -> list[str]:
    if profile is None:
        return list(_DEFAULT_SURFACES)
    surfaces = [s for s in profile.profile_surfaces() if "/" not in s and "namespace" not in s]
    return surfaces or list(_DEFAULT_SURFACES)


def _format_surface_cell(surface: str, colls: dict[str, Any]) -> str:
    if surface == "github":
        return _format_github_cell(colls.get("github"))
    info = colls.get(surface)
    if info is None:
        return "-"
    if hasattr(info, "status"):
        return str(info.status)
    return str(info.get("status", "-"))


def render_review_markdown(
    project: dict[str, Any],
    survivors: list[dict[str, Any]],
    rules: list[Any],
    reviews: list[dict[str, Any]],
    *,
    held_back: int = 0,
    require_reasoning: bool = False,
    profile: DomainProfile | None = None,
    include_disqualified: bool = False,
) -> str:
    today = datetime.now(UTC).strftime("%Y-%m-%d")
    slug = project["slug"]
    brief = project.get("brief_json") or {}
    desc = str(brief.get("description") or "").strip()
    resolved_profile = _resolve_profile(project, profile)
    required_surfaces = resolved_profile.required_surfaces if resolved_profile else []
    surfaces = _table_surfaces(resolved_profile)

    filtered_survivors: list[dict[str, Any]] = []
    disqualified_count = 0
    for row in survivors:
        gate = evaluate_registry_gate(row.get("collisions"), required_surfaces)
        if not gate.passed and not include_disqualified:
            disqualified_count += 1
            continue
        filtered_survivors.append(row)

    lines = [
        f"# Naming Review Doc — `{slug}` ({today})",
        "",
        f"> Profile: `{project.get('domain_profile', 'oss-package')}` | "
        "Fill in `Verdict` (`liked`, `shortlisted`, `locked`, `rejected`, `batch_skipped`) "
        "and `Feedback`, then run `novel-name import-review -p "
        f"{slug} -f <this-file>`.",
        "",
    ]
    if desc:
        lines.extend([f"**Brief:** {desc}", ""])
    if held_back:
        lines.extend(
            [
                f"{held_back} more survivors have not passed the dictation check. "
                f"Run `novel-name dictation -p {slug}` to test the untested ones.",
                "",
            ]
        )
    if disqualified_count:
        lines.extend(
            [
                f"{disqualified_count} candidates were excluded by the hard registry gate "
                f"({', '.join(required_surfaces)}).",
                "",
            ]
        )
    if rules:
        lines.append("## Active Taste Rules")
        for r in rules[:20]:
            lines.append(f"- `{r.polarity}` (`{r.rule_type}`): {r.pattern_or_text}")
        lines.append("")

    review_by_name = {r["name"].lower(): r for r in reviews}
    header_cells = [
        "Name",
        "Meaning / Connection",
        "Reasoning",
        "Domain",
        *(_SURFACE_HEADERS.get(s, s) for s in surfaces),
        "Dictation",
        "Verdict",
        "Feedback",
    ]
    lines.extend(
        [
            "## Candidates",
            "",
            "| " + " | ".join(header_cells) + " |",
            "| " + " | ".join(["---"] * len(header_cells)) + " |",
        ]
    )
    missing_reasoning = []
    for row in filtered_survivors:
        name = row["name"]
        meta = row.get("generation_meta") or {}
        raw_meaning = (
            meta.get("meaning")
            or meta.get("definition")
            or meta.get("title")
            or row.get("generator_name")
            or ""
        )
        meaning = " ".join(str(raw_meaning).splitlines()).replace("|", "/")[:90]
        reasoning = ""
        for value in (row.get("evaluation_rationale"), meta.get("reasoning"), meta.get("meaning")):
            if isinstance(value, str) and value.strip():
                reasoning = " ".join(value.strip().splitlines()).replace("|", "/")
                break
        if not reasoning:
            missing_reasoning.append(name)
        raw_domain = meta.get("domain") or meta.get("source") or row.get("generator_name") or ""
        domain = str(raw_domain).replace("|", "/")[:30]
        colls = row.get("collisions") or {}
        surface_cells = [_format_surface_cell(s, colls) for s in surfaces]
        existing = review_by_name.get(name.lower())
        verdict = existing["verdict"] if existing else ""
        feedback = str(existing.get("feedback_note") or "").replace("|", "/") if existing else ""
        spoken = dictation_label(row["dictation"])
        cells = [
            f"`{name}`",
            meaning,
            reasoning or "Missing reasoning",
            domain,
            *surface_cells,
            spoken,
            verdict,
            feedback,
        ]
        lines.append("| " + " | ".join(cells) + " |")
    if require_reasoning and missing_reasoning:
        raise ValueError(f"missing-reasoning: {', '.join(missing_reasoning)}")
    lines.append("")
    return "\n".join(lines)


def parse_review_markdown(text: str) -> list[dict[str, str]]:
    """Parse Verdict + Feedback rows from a Naming Review Doc Markdown table."""
    parsed: list[dict[str, str]] = []
    verdict_at = 7
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line.startswith("|") or not line.endswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        if len(cells) < 6:
            continue
        first = cells[0].strip("` ").lower()
        if first == "name" and "Verdict" in cells:
            verdict_at = cells.index("Verdict")
        if len(cells) < verdict_at + 2:
            continue
        if not first or first in ("name", "---") or set(first) <= {"-", ":"}:
            continue
        verdict = cells[verdict_at].strip("` ").lower()
        feedback = cells[verdict_at + 1].strip()
        if verdict in _VERDICT_SET:
            parsed.append({"name": first, "verdict": verdict, "feedback_note": feedback})
    return parsed


def import_review_markdown(
    store: StorageAdapter,
    project_id: str,
    text: str,
    *,
    batch_id: str | None = None,
) -> int:
    rows = parse_review_markdown(text)
    count = 0
    for row in rows:
        store.record_review(
            project_id,
            row["name"],
            row["verdict"],
            feedback_note=row["feedback_note"],
            batch_id=batch_id,
        )
        count += 1
    return count


_REJECTED_LINE_RE = re.compile(r"(?:rejected|hard no|avoid|disliked)\s*[:\-]\s*(.+)", re.IGNORECASE)
_LOCKED_LINE_RE = re.compile(
    r"(?:locked|decided|chosen)\s*[:\-]\s*`?([a-z][a-z0-9-]{1,24})`?", re.IGNORECASE
)


def import_transcript_text(
    store: StorageAdapter,
    project_id: str | None,
    text: str,
) -> dict[str, int]:
    """Extract taste rules and explicit locked/rejected names from a naming transcript."""
    rules_added = 0
    reviews_added = 0
    scope = "project" if project_id else "global"
    for raw_line in text.splitlines():
        line = raw_line.strip().lstrip("-*• ").strip()
        if not line:
            continue
        m_rej = _REJECTED_LINE_RE.search(line)
        if m_rej:
            body = m_rej.group(1).strip()
            tokens = re.findall(r"`([a-z][a-z0-9-]{1,24})`", body)
            if tokens and project_id:
                for tok in tokens:
                    store.record_review(
                        project_id,
                        tok,
                        "rejected",
                        reason_tags=["transcript"],
                        feedback_note=body[:200],
                    )
                    reviews_added += 1
            else:
                store.add_taste_rule(
                    polarity="exclude",
                    rule_type="note",
                    pattern_or_text=body[:200],
                    scope=scope,
                    project_id=project_id,
                )
                rules_added += 1
            continue
        m_lock = _LOCKED_LINE_RE.search(line)
        if m_lock and project_id:
            store.record_review(
                project_id,
                m_lock.group(1).lower(),
                "locked",
                reason_tags=["transcript"],
                feedback_note=line[:200],
            )
            reviews_added += 1
    return {"taste_rules": rules_added, "reviews": reviews_added}
