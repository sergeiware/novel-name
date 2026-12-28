"""Phone and desktop review queue web server (zero external web dependencies)."""

from __future__ import annotations

import json
import logging
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import Any
from urllib.parse import parse_qs, urlparse

from naming_engine.review_queue import (
    ContinuousSweepLoop,
    get_ranked_queue,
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


def _load_html_page() -> str:
    return files("naming_engine").joinpath("web_ui.html").read_text(encoding="utf-8")


def _strip_prefix(path: str, prefix: str) -> str:
    clean_prefix = prefix.rstrip("/")
    if clean_prefix and (path == clean_prefix or path.startswith(clean_prefix + "/")):
        rest = path[len(clean_prefix) :]
        return rest or "/"
    return path


def create_review_server(
    store: StorageAdapter,
    *,
    host: str = "127.0.0.1",
    port: int = 8525,
    prefix: str = "",
) -> ThreadingHTTPServer:
    """Create the HTTP server serving the review queue UI and JSON API."""
    html_page = _load_html_page()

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

        def _send_svg(self, svg: str) -> None:
            raw = svg.encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Cache-Control", "public, max-age=86400")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            route = _strip_prefix(parsed.path, prefix)
            qs = parse_qs(parsed.query)
            if route in ("/", ""):
                self._send_html(html_page)
                return
            if route in ("/favicon.svg", "/favicon.ico"):
                self._send_svg(FAVICON_SVG)
                return
            if route == "/healthz":
                self._send_json(HTTPStatus.OK, {"ok": True})
                return
            if route == "/api/projects":
                self._send_json(HTTPStatus.OK, {"projects": list_projects_summary(store)})
                return
            if route == "/api/queue":
                project = (qs.get("project") or [""])[0].strip()
                limit = int((qs.get("limit") or ["80"])[0])
                include_filtered = (qs.get("include_filtered") or ["0"])[0] in ("1", "true")
                if not project:
                    projects = list_projects_summary(store)
                    project = projects[0]["slug"] if projects else ""
                if not project:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "No projects found"})
                    return
                try:
                    data = get_ranked_queue(
                        store, project, limit=limit, include_filtered=include_filtered
                    )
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
                        limit=limit,
                    )
                    self._send_json(HTTPStatus.OK, result)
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
                    limit=limit,
                )
                self._send_json(HTTPStatus.OK, result)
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
