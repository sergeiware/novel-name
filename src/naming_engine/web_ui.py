"""Phone and desktop review queue web server (zero external web dependencies)."""

from __future__ import annotations

import json
import logging
import struct
import threading
import time
import zlib
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any
from urllib.parse import parse_qs, urlparse

from naming_engine.review_queue import (
    ContinuousSweepLoop,
    get_ranked_queue,
    get_shortlist_candidates,
    list_projects_summary,
    submit_answer,
    undo_answer,
)
from naming_engine.storage.adapter import StorageAdapter

LOGGER = logging.getLogger(__name__)

FAVICON_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
    '<rect width="32" height="32" rx="7" fill="#0f172a"/>'
    '<path d="M8 23V9h3.4l8.8 10.6V9H24v14h-3.4l-8.8-10.6V23H8z" fill="#38bdf8"/>'
    '<circle cx="23.5" cy="8.5" r="2.5" fill="#22c55e"/>'
    "</svg>"
)


def _make_touch_icon_png(size: int = 180) -> bytes:
    """Generate a valid solid-slate + sky-blue monogram PNG for apple-touch-icon."""

    def _chunk(tag: bytes, data: bytes) -> bytes:
        return (
            struct.pack("!I", len(data))
            + tag
            + data
            + struct.pack("!I", zlib.crc32(tag + data) & 0xFFFFFFFF)
        )

    bg = bytes((15, 23, 42))
    fg = bytes((56, 189, 248))
    rows = bytearray()
    pad = size // 4
    bar = max(12, size // 10)
    for y in range(size):
        rows.append(0)
        for x in range(size):
            in_box = pad <= x < size - pad and pad <= y < size - pad
            in_left = in_box and x < pad + bar
            in_right = in_box and x >= size - pad - bar
            in_diag = in_box and abs((x - pad) - (y - pad)) < bar
            rows.extend(fg if (in_left or in_right or in_diag) else bg)
    ihdr = struct.pack("!IIBBBBB", size, size, 8, 2, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(bytes(rows), 6))
        + _chunk(b"IEND", b"")
    )


APPLE_TOUCH_ICON_PNG = _make_touch_icon_png(180)
ICON_192_PNG = _make_touch_icon_png(192)
ICON_512_PNG = _make_touch_icon_png(512)


def _load_html_page(prefix: str = "") -> str:
    clean_prefix = prefix.rstrip("/")
    raw = files("naming_engine").joinpath("web_ui.html").read_text(encoding="utf-8")
    return raw.replace("__ASSET_PREFIX__", clean_prefix)


def _strip_prefix(path: str, prefix: str) -> str:
    clean_prefix = prefix.rstrip("/")
    if clean_prefix and (path == clean_prefix or path.startswith(clean_prefix + "/")):
        rest = path[len(clean_prefix) :]
        return rest or "/"
    return path


def _slice_queue_payload(payload: dict[str, Any], *, offset: int, limit: int) -> dict[str, Any]:
    full_queue = list(payload.get("queue") or [])
    safe_offset = max(0, offset)
    safe_limit = max(1, limit)
    page = full_queue[safe_offset : safe_offset + safe_limit]
    return {
        **payload,
        "queue": page,
        "offset": safe_offset,
        "limit": safe_limit,
        "total_waiting": len(full_queue),
        "has_more": (safe_offset + len(page)) < len(full_queue),
    }


class _QueueCache:
    """Thread-safe warm cache for sub-100ms initial queue loads with background refresh."""

    def __init__(self, store: StorageAdapter, *, ttl_seconds: float = 15.0) -> None:
        self._store = store
        self._ttl = ttl_seconds
        self._lock = threading.Lock()
        self._projects: list[dict[str, Any]] | None = None
        self._projects_at: float = 0.0
        self._queues: dict[str, tuple[float, dict[str, Any]]] = {}
        self._refreshing: set[str] = set()

    def _refresh_projects_sync(self) -> list[dict[str, Any]]:
        summary = list_projects_summary(self._store)
        with self._lock:
            self._projects = summary
            self._projects_at = time.monotonic()
        return summary

    def _refresh_queue_sync(self, project: str) -> dict[str, Any]:
        payload = get_ranked_queue(self._store, project, limit=500)
        now = time.monotonic()
        with self._lock:
            self._queues[project] = (now, payload)
            if self._projects is not None:
                waiting = int((payload.get("stats") or {}).get("waiting_count", 0))
                for p in self._projects:
                    if p.get("slug") == project:
                        p["waiting_count"] = waiting
                        break
        return payload

    def _spawn_refresh(self, key: str, fn: Any) -> None:
        with self._lock:
            if key in self._refreshing:
                return
            self._refreshing.add(key)

        def _run() -> None:
            try:
                fn()
            except Exception as exc:
                LOGGER.debug("Background cache refresh failed for %s: %s", key, exc)
            finally:
                with self._lock:
                    self._refreshing.discard(key)

        threading.Thread(target=_run, name=f"nn-cache-{key}", daemon=True).start()

    def warm_async(self) -> None:
        def _warm() -> None:
            try:
                projects = self._refresh_projects_sync()
                ordered = sorted(
                    projects,
                    key=lambda p: (
                        p.get("waiting_count", 0) == 0,
                        p.get("status") != "active",
                    ),
                )
                for proj in ordered[:2]:
                    slug = str(proj.get("slug") or "")
                    if slug:
                        self._refresh_queue_sync(slug)
            except Exception as exc:
                LOGGER.debug("Startup cache warm failed: %s", exc)

        threading.Thread(target=_warm, name="nn-cache-warm", daemon=True).start()

    def get_projects(self) -> list[dict[str, Any]]:
        now = time.monotonic()
        with self._lock:
            cached = self._projects
            age = now - self._projects_at
        if cached is not None:
            if age >= self._ttl:
                self._spawn_refresh("__projects__", self._refresh_projects_sync)
            return [dict(p) for p in cached]
        return self._refresh_projects_sync()

    def get_queue(
        self,
        project: str,
        *,
        offset: int = 0,
        limit: int = 30,
        include_filtered: bool = False,
    ) -> dict[str, Any]:
        if include_filtered:
            payload = get_ranked_queue(
                self._store, project, limit=max(offset + limit, 80), include_filtered=True
            )
            return _slice_queue_payload(payload, offset=offset, limit=limit)
        now = time.monotonic()
        with self._lock:
            entry = self._queues.get(project)
        if entry is not None:
            cached_at, payload = entry
            if (now - cached_at) >= self._ttl:
                self._spawn_refresh(f"q:{project}", lambda p=project: self._refresh_queue_sync(p))
            return _slice_queue_payload(payload, offset=offset, limit=limit)
        payload = self._refresh_queue_sync(project)
        return _slice_queue_payload(payload, offset=offset, limit=limit)

    def apply_mutation(self, project: str, payload: dict[str, Any]) -> None:
        now = time.monotonic()
        with self._lock:
            self._queues[project] = (now, payload)
            if self._projects is not None:
                waiting = int((payload.get("stats") or {}).get("waiting_count", 0))
                for p in self._projects:
                    if p.get("slug") == project:
                        p["waiting_count"] = waiting
                        break


def create_review_server(
    store: StorageAdapter,
    *,
    host: str = "127.0.0.1",
    port: int = 8525,
    prefix: str = "",
) -> ThreadingHTTPServer:
    """Create the HTTP server serving the review queue UI and JSON API."""
    html_page = _load_html_page(prefix)
    clean_prefix = prefix.rstrip("/")
    manifest_json = json.dumps(
        {
            "name": "novel-name Review Queue",
            "short_name": "novel-name",
            "start_url": f"{clean_prefix}/",
            "display": "standalone",
            "background_color": "#0b1120",
            "theme_color": "#0f172a",
            "icons": [
                {
                    "src": f"{clean_prefix}/favicon.svg",
                    "sizes": "any",
                    "type": "image/svg+xml",
                },
                {
                    "src": f"{clean_prefix}/apple-touch-icon.png",
                    "sizes": "180x180",
                    "type": "image/png",
                },
                {
                    "src": f"{clean_prefix}/icon-192.png",
                    "sizes": "192x192",
                    "type": "image/png",
                    "purpose": "any maskable",
                },
                {
                    "src": f"{clean_prefix}/icon-512.png",
                    "sizes": "512x512",
                    "type": "image/png",
                    "purpose": "any maskable",
                },
            ],
        }
    ).encode("utf-8")
    cache = _QueueCache(store)
    cache.warm_async()

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args: Any) -> None:
            LOGGER.info("%s - %s", self.address_string(), fmt % args)

        def _send_json(self, status: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, default=str).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_html(self, html: str) -> None:
            raw = html.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _send_bytes(
            self, payload: bytes, content_type: str, cache_control: str = "public, max-age=86400"
        ) -> None:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Cache-Control", cache_control)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            route = _strip_prefix(parsed.path, prefix)
            qs = parse_qs(parsed.query)
            if route in ("/", ""):
                self._send_html(html_page)
                return
            if route in ("/favicon.svg", "/favicon.ico"):
                self._send_bytes(FAVICON_SVG.encode("utf-8"), "image/svg+xml; charset=utf-8")
                return
            if route == "/apple-touch-icon.png":
                self._send_bytes(APPLE_TOUCH_ICON_PNG, "image/png")
                return
            if route == "/icon-192.png":
                self._send_bytes(ICON_192_PNG, "image/png")
                return
            if route == "/icon-512.png":
                self._send_bytes(ICON_512_PNG, "image/png")
                return
            if route == "/manifest.webmanifest":
                self._send_bytes(manifest_json, "application/manifest+json; charset=utf-8")
                return
            if route == "/healthz":
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
            if route == "/api/projects":
                self._send_json(HTTPStatus.OK, {"projects": cache.get_projects()})
                return
            if route == "/api/queue":
                project = (qs.get("project") or [""])[0].strip()
                offset = int((qs.get("offset") or ["0"])[0])
                limit = int((qs.get("limit") or ["30"])[0])
                include_filtered = (qs.get("include_filtered") or ["0"])[0] in ("1", "true")
                if not project:
                    projects = cache.get_projects()
                    project = projects[0]["slug"] if projects else ""
                if not project:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "No projects found"})
                    return
                try:
                    data = cache.get_queue(
                        project,
                        offset=offset,
                        limit=limit,
                        include_filtered=include_filtered,
                    )
                    self._send_json(HTTPStatus.OK, data)
                except ValueError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            if route == "/api/candidates":
                project = (qs.get("project") or [""])[0].strip()
                limit = int((qs.get("limit") or ["200"])[0])
                if not project:
                    projects = cache.get_projects()
                    project = projects[0]["slug"] if projects else ""
                if not project:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "No projects found"})
                    return
                try:
                    data = get_shortlist_candidates(store, project, limit=limit)
                    self._send_json(HTTPStatus.OK, data)
                except ValueError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": str(exc)})
                return
            if route == "/api/history":
                project = (qs.get("project") or [""])[0].strip()
                limit = int((qs.get("limit") or ["80"])[0])
                proj = store.get_project(project) if project else None
                if proj is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Unknown project"})
                    return
                reviews = store.list_reviews(proj["id"])[:limit]
                self._send_json(HTTPStatus.OK, {"project": project, "reviews": reviews})
                return
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            route = _strip_prefix(parsed.path, prefix)
            if route not in ("/api/answer", "/api/undo"):
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
                return
            length = int(self.headers.get("Content-Length") or "0")
            if length <= 0 or length > 65536:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid request body"})
                return
            try:
                body = json.loads(self.rfile.read(length).decode("utf-8"))
            except ValueError:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Invalid JSON"})
                return
            if not isinstance(body, dict):
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Expected JSON object"})
                return
            project = str(body.get("project") or "").strip()
            limit = int(body.get("limit") or 80)
            if route == "/api/undo":
                if not project:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": "project is required"})
                    return
                review_id = str(body.get("review_id") or "").strip() or None
                name = str(body.get("name") or "").strip() or None
                restore_stage = str(body.get("restore_stage_status") or "verified_clean").strip()
                try:
                    result = undo_answer(
                        store,
                        project,
                        review_id=review_id,
                        name=name,
                        restore_stage_status=restore_stage,
                        limit=500,
                    )
                    cache.apply_mutation(project, result)
                    self._send_json(
                        HTTPStatus.OK, _slice_queue_payload(result, offset=0, limit=limit)
                    )
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
                return
            name = str(body.get("name") or "").strip()
            action = str(body.get("action") or "").strip()
            reason_tags = body.get("reason_tags") or []
            feedback_note = str(body.get("feedback_note") or "")
            if not project or not name or not action:
                self._send_json(
                    HTTPStatus.BAD_REQUEST, {"error": "project, name, and action are required"}
                )
                return
            try:
                result = submit_answer(
                    store,
                    project,
                    name=name,
                    action=action,
                    reason_tags=reason_tags if isinstance(reason_tags, list) else [],
                    feedback_note=feedback_note,
                    limit=500,
                )
                cache.apply_mutation(project, result)
                self._send_json(HTTPStatus.OK, _slice_queue_payload(result, offset=0, limit=limit))
            except ValueError as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})

    return ThreadingHTTPServer((host, port), Handler)


def serve_review_ui(
    store: StorageAdapter,
    *,
    host: str = "127.0.0.1",
    port: int = 8525,
    prefix: str = "",
    project_slug: str | None = None,
    with_loop: bool = False,
    min_buffer: int = 80,
    interval_seconds: float = 120.0,
) -> None:
    """Run the review queue server (and optional background sweep loop) until interrupted."""
    loop: ContinuousSweepLoop | None = None
    if with_loop:
        loop = ContinuousSweepLoop(
            store,
            project_slug=project_slug,
            min_buffer=min_buffer,
            interval_seconds=interval_seconds,
        )
        loop.start()
    server = create_review_server(store, host=host, port=port, prefix=prefix)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        if loop is not None:
            loop.stop()
