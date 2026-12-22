"""Zero-dependency stdio JSON-RPC MCP server for Stage 4/5 agentic review."""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from naming_engine import __version__
from naming_engine.generators import run_generators
from naming_engine.prefilter import prefilter_candidates
from naming_engine.profiles import load_profile
from naming_engine.storage.adapter import StorageAdapter
from naming_engine.verifiers import AsyncVerificationRunner, classify_candidate_outcome

TOOLS: list[dict[str, Any]] = [
    {
        "name": "naming_list_projects",
        "description": "List all naming projects with their domain profiles and briefs.",
        "inputSchema": {"type": "object", "properties": {}, "required": []},
    },
    {
        "name": "naming_get_taste_context",
        "description": (
            "Return global and project taste rules plus prior liked/shortlisted/rejected verdicts."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {"project": {"type": "string", "description": "Optional project slug."}},
            "required": [],
        },
    },
    {
        "name": "naming_generate",
        "description": "Run Stage 1 programmatic generators and Stage 2 pre-filtering.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "limit": {"type": "integer"},
                "generators": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["project"],
        },
    },
    {
        "name": "naming_verify",
        "description": "Run Stage 3 async collision verification with global TTL cache.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "limit": {"type": "integer"},
                "surfaces": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["project"],
        },
    },
    {
        "name": "naming_get_survivors",
        "description": "Return verified collision-free survivors for Stage 4/5 review.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "limit": {"type": "integer"},
                "include_soft": {"type": "boolean"},
            },
            "required": ["project"],
        },
    },
    {
        "name": "naming_record_review",
        "description": (
            "Record a review verdict (liked, shortlisted, locked, rejected, batch_skipped)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "project": {"type": "string"},
                "name": {"type": "string"},
                "verdict": {
                    "type": "string",
                    "enum": ["liked", "shortlisted", "locked", "rejected", "batch_skipped"],
                },
                "reason_tags": {"type": "array", "items": {"type": "string"}},
                "note": {"type": "string"},
            },
            "required": ["project", "name", "verdict"],
        },
    },
]


def _call_tool(storage: StorageAdapter, name: str, args: dict[str, Any]) -> dict[str, Any]:
    if name == "naming_list_projects":
        return {"projects": storage.list_projects()}

    if name == "naming_get_taste_context":
        proj_slug = args.get("project")
        proj = storage.get_project(proj_slug) if proj_slug else None
        rules = storage.get_taste_rules(proj["id"] if proj else None)
        reviews = storage.list_reviews(proj["id"] if proj else None)
        return {"project": proj, "taste_rules": rules, "reviews": reviews}

    if name == "naming_generate":
        proj = storage.get_project(args["project"])
        if not proj:
            raise ValueError(f"Project {args['project']!r} not found")
        profile = load_profile(
            proj["domain_profile"], overrides=proj["brief"].get("profile_overrides")
        )
        gen_names = args.get("generators") or profile.default_generators
        limit = int(args.get("limit") or 500)
        run_id = storage.create_generation_run(
            proj["id"], {"generators": gen_names, "limit": limit}
        )
        seeds = run_generators(gen_names, proj["brief"], profile, limit=limit)
        rules = storage.get_taste_rules(proj["id"])
        excluded = storage.get_excluded_names(proj["id"])
        kept, dropped = prefilter_candidates(seeds, profile, rules, excluded)
        inserted = storage.insert_candidates(proj["id"], run_id, kept)
        return {
            "project": proj["slug"],
            "run_id": run_id,
            "raw": len(seeds),
            "filtered": len(kept),
            "inserted": inserted,
            "dropped": dropped,
        }

    if name == "naming_verify":
        proj = storage.get_project(args["project"])
        if not proj:
            raise ValueError(f"Project {args['project']!r} not found")
        profile = load_profile(
            proj["domain_profile"], overrides=proj["brief"].get("profile_overrides")
        )
        limit = int(args.get("limit") or 100)
        cands = storage.list_candidates(proj["id"], stage_statuses=["filtered"], limit=limit)
        if not cands:
            return {"project": proj["slug"], "checked": 0, "outcomes": {}}
        runner = AsyncVerificationRunner(storage, profile)
        ver_res = asyncio.run(
            runner.verify_names(
                [c["normalized_name"] for c in cands], surfaces_override=args.get("surfaces")
            )
        )
        counts: dict[str, int] = {}
        for c in cands:
            outcome = classify_candidate_outcome(ver_res.get(c["normalized_name"], {}))
            storage.update_candidate_status(c["id"], outcome)
            counts[outcome] = counts.get(outcome, 0) + 1
        return {"project": proj["slug"], "checked": len(cands), "outcomes": counts}

    if name == "naming_get_survivors":
        proj = storage.get_project(args["project"])
        if not proj:
            raise ValueError(f"Project {args['project']!r} not found")
        include_soft = bool(args.get("include_soft", True))
        limit = int(args.get("limit") or 50)
        rows = storage.get_survivors(proj["id"], limit=limit, include_soft=include_soft)
        return {"project": proj["slug"], "count": len(rows), "survivors": rows}

    if name == "naming_record_review":
        proj = storage.get_project(args["project"])
        if not proj:
            raise ValueError(f"Project {args['project']!r} not found")
        rec = storage.record_review(
            proj["id"],
            args["name"],
            args["verdict"],
            reason_tags=args.get("reason_tags") or [],
            feedback_note=args.get("note") or "",
        )
        return {"review": rec}

    raise KeyError(f"Unknown tool: {name}")


def handle_rpc_message(storage: StorageAdapter, msg: dict[str, Any]) -> dict[str, Any] | None:
    req_id = msg.get("id")
    method = msg.get("method")
    if req_id is None:
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "result": {
                "protocolVersion": "2025-03-26",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "name-gen", "version": __version__},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        params = msg.get("params") or {}
        try:
            payload = _call_tool(
                storage, str(params.get("name") or ""), dict(params.get("arguments") or {})
            )
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [
                        {"type": "text", "text": json.dumps(payload, indent=2, default=str)}
                    ],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"content": [{"type": "text", "text": str(exc)}], "isError": True},
            }
    return {
        "jsonrpc": "2.0",
        "id": req_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_stdio_server(storage: StorageAdapter) -> None:
    storage.init_db()
    for line in sys.stdin:
        raw = line.strip()
        if not raw:
            continue
        try:
            msg = json.loads(raw)
        except json.JSONDecodeError:
            resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": -32700, "message": "Parse error"},
            }
        else:
            resp = handle_rpc_message(storage, msg)
        if resp is not None:
            sys.stdout.write(json.dumps(resp) + "\n")
            sys.stdout.flush()
