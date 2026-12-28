from __future__ import annotations

import argparse
import asyncio
import os
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from threading import RLock

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool
from tailnet_app_kit import contract
from tailnet_app_kit.declaration import load_declaration
from tailnet_app_kit.live import CachedReader, UpstreamError, attach_live
from tailnet_app_kit.member import attach_member, run_member
from tailnet_app_kit.request_guard import RequestGuard

from naming_engine.review_queue import (
    ContinuousSweepLoop,
    get_ranked_queue,
    get_shortlist_candidates,
    list_projects_summary,
    submit_answer,
    undo_answer,
)
from naming_engine.storage.adapter import StorageAdapter

from .access import Access, ReviewGuard

ROOT = Path(__file__).resolve().parents[2]


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project: str = Field(min_length=1, max_length=200)
    name: str = Field(min_length=1, max_length=200)
    action: str = Field(min_length=1, max_length=40)
    reason_tags: list[str] = Field(default_factory=list, max_length=30)
    feedback_note: str = Field(default="", max_length=10000)


class Undo(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    project: str = Field(min_length=1, max_length=200)
    review_id: str | None = None
    name: str | None = None
    restore_stage_status: str = "verified_clean"


def create_app(
    store: StorageAdapter,
    *,
    root: Path = ROOT,
    with_loop: bool = False,
    project_slug: str | None = None,
    min_buffer: int = 80,
    interval_seconds: float = 120,
) -> FastAPI:
    declaration = load_declaration(root / "webapp.toml")
    access = Access.load()
    lock = RLock()

    def read_state() -> dict:
        try:
            return snapshot()
        except Exception:
            raise RuntimeError("database unavailable") from None

    def snapshot() -> dict:
        with lock:
            projects = list_projects_summary(store)
            return {
                "projects": projects,
                "reviews": {
                    p["slug"]: {
                        "ranked": get_ranked_queue(store, p["slug"], limit=0),
                        "filtered": get_ranked_queue(
                            store, p["slug"], limit=0, include_filtered=True
                        ),
                        "candidates": get_shortlist_candidates(store, p["slug"], limit=0)[
                            "candidates"
                        ],
                        "history": store.list_reviews(store.get_project(p["slug"])["id"]),
                    }
                    for p in projects
                },
            }

    connect_args = {"timeout": 1} if store.dialect == "sqlite" else {"connect_timeout": 1}
    health_engine = create_engine(store.engine.url, poolclass=NullPool, connect_args=connect_args)

    def database_healthy() -> bool:
        with health_engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        return True

    @asynccontextmanager
    async def lifespan(_app):
        loop = None
        if with_loop:
            loop = ContinuousSweepLoop(
                store,
                project_slug=project_slug,
                min_buffer=min_buffer,
                interval_seconds=interval_seconds,
            )
            loop.start()
        try:
            yield
        finally:
            if loop is not None:
                loop.stop()
            health_engine.dispose()

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)
    attach_member(
        app,
        declaration,
        allowlist=access.users,
        dependency_checks={"database": database_healthy},
    )
    guard = next(item for item in app.user_middleware if item.cls is RequestGuard)
    guard.cls = ReviewGuard
    guard.kwargs = {"access": access}
    reader = attach_live(
        app, CachedReader(read_state, interval_seconds=declaration.poll_interval_seconds)
    )

    refreshes: set[asyncio.Task] = set()

    async def refresh_state() -> None:
        with suppress(UpstreamError):
            await reader.get(force=True)

    @app.get("/api/answer")
    @app.get("/api/undo")
    async def authorization() -> dict:
        return {"authorized": True}

    async def mutate(request: Request, model: type[Answer] | type[Undo]) -> JSONResponse:
        raw = bytearray()
        async for chunk in request.stream():
            raw.extend(chunk)
            if len(raw) > 65536:
                return JSONResponse({"error": "Request body too large"}, status_code=413)
        try:
            body = model.model_validate_json(raw)
        except ValidationError:
            return JSONResponse({"error": "Invalid request body"}, status_code=400)

        def save() -> dict:
            with lock:
                if isinstance(body, Answer):
                    return submit_answer(
                        store,
                        body.project,
                        name=body.name,
                        action=body.action,
                        reason_tags=body.reason_tags,
                        feedback_note=body.feedback_note,
                        limit=0,
                    )
                return undo_answer(
                    store,
                    body.project,
                    review_id=body.review_id,
                    name=body.name,
                    restore_stage_status=body.restore_stage_status,
                    limit=0,
                )

        try:
            result = await asyncio.to_thread(save)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        refresh = asyncio.create_task(refresh_state())
        refreshes.add(refresh)
        refresh.add_done_callback(refreshes.discard)
        await asyncio.sleep(0)
        return JSONResponse(result)

    @app.post("/api/answer")
    async def answer(request: Request) -> JSONResponse:
        return await mutate(request, Answer)

    @app.post("/api/undo")
    async def undo(request: Request) -> JSONResponse:
        return await mutate(request, Undo)

    @app.get("/")
    @app.get("/review")
    def index() -> FileResponse:
        return FileResponse(root / "dist/index.html")

    app.mount("/", StaticFiles(directory=root / "dist", check_dir=False), name="frontend")
    return app


def demo_store(directory: Path) -> StorageAdapter:
    from naming_engine.models import CandidateSeed

    store = StorageAdapter(f"sqlite:///{directory / 'review.db'}")
    store.init_db()
    for slug in ("demo", "empty"):
        store.create_project(slug, "oss-creative", {"description": "Disposable review practice"})
    project = store.get_project("demo")
    store.upsert_candidates(
        project["id"],
        [
            (CandidateSeed(name=name, generator_name="demo"), 0.85)
            for name in ("kestrel", "caldera", "meridian", "tessel")
        ],
        stage_status="verified_clean",
    )
    store.upsert_candidates(
        project["id"],
        [(CandidateSeed(name="lumina", generator_name="demo"), 0.85)],
        stage_status="filtered",
    )
    for candidate in store.list_candidates(project["id"]):
        store.record_evaluation(
            candidate["id"],
            model_id="meaning-judge-v1",
            composite_score=85,
            rubric_scores={"meaning_fit": 85, "passed": True},
            rationale="A concise, memorable project name.",
        )
    return store


def serve(
    store: StorageAdapter,
    *,
    host: str = "127.0.0.1",
    port: int = 8525,
    **options,
) -> None:
    os.environ[contract.PORT_ENV] = str(port)
    try:
        run_member(create_app(store, **options), host=host)
    finally:
        store.engine.dispose()


def main() -> None:
    from tempfile import TemporaryDirectory

    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["serve"])
    parser.add_argument("--host", default=os.environ.get(contract.HOST_ENV, "127.0.0.1"))
    parser.add_argument("--port", type=int, default=int(os.environ.get(contract.PORT_ENV, "8525")))
    parser.add_argument("--demo", action="store_true")
    parser.add_argument("--with-loop", action="store_true")
    args = parser.parse_args()
    if args.demo and args.with_loop:
        parser.error("--demo cannot run the search loop")
    if args.demo:
        with TemporaryDirectory(prefix="review-demo-") as directory:
            serve(demo_store(Path(directory)), host=args.host, port=args.port)
    else:
        store = StorageAdapter()
        store.init_db()
        serve(store, host=args.host, port=args.port, with_loop=args.with_loop)
