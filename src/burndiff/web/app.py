"""Serve the local API and the bundled frontend."""

import asyncio
import logging
import sqlite3
import webbrowser
from contextlib import asynccontextmanager, closing, suppress
from pathlib import Path
from threading import Event, Thread

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from burndiff.analysis.pricing import load_pricing
from burndiff.analysis.read_model import refresh_read_model
from burndiff.ir.db import connect

from .api import router
from .tools import refresh_tool_profiles

STATIC = Path(__file__).with_name("static")
_LOG = logging.getLogger(__name__)


def create_app(db: Path, *, ingest_token: str | None = None) -> FastAPI:
    refresh = asyncio.Event()
    tools_dirty = asyncio.Event()
    stopped = Event()

    async def tools_loop():
        await tools_dirty.wait()
        while True:
            tools_dirty.clear()
            try:
                await asyncio.to_thread(refresh_tool_profiles, db, stopped.is_set)
            except (sqlite3.Error, ValueError):
                _LOG.exception("Could not refresh tool profiles")
            try:
                await asyncio.wait_for(tools_dirty.wait(), timeout=30)
            except TimeoutError:
                pass

    def refresh_once() -> None:
        refresh_read_model(db, load_pricing())

    async def refresh_loop() -> None:
        while True:
            await refresh.wait()
            refresh.clear()
            try:
                await asyncio.to_thread(refresh_once)
            except sqlite3.Error:
                _LOG.exception("Could not refresh the dashboard read model")
            finally:
                tools_dirty.set()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # Initialize an empty database before serving read snapshots.
        try:
            with closing(connect(db)):
                pass
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode & 255 != sqlite3.SQLITE_READONLY:
                raise
        loop = asyncio.get_running_loop()
        app.state.schedule_refresh = lambda: loop.call_soon_threadsafe(refresh.set)
        refresh.set()
        worker = asyncio.create_task(refresh_loop())
        stopped.clear()
        tools_worker = asyncio.create_task(tools_loop())
        try:
            yield
        finally:
            stopped.set()
            for task in (worker, tools_worker):
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title="burndiff", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.db = db
    app.include_router(router)
    if ingest_token:
        from .ingest import ingest_router

        app.include_router(ingest_router(db, ingest_token, refresh.set))

    index = STATIC / "index.html"
    if (STATIC / "assets").is_dir():
        app.mount("/assets", StaticFiles(directory=STATIC / "assets"), name="assets")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def home():
        if index.is_file():
            return FileResponse(index, media_type="text/html")
        return HTMLResponse(
            '<!doctype html><html lang="en"><title>burndiff</title>'
            "<h1>The burndiff UI bundle is missing</h1>"
            "<p>Use a bundled wheel or build from source with "
            "<code>pnpm --dir ui install --frozen-lockfile</code> and "
            "<code>pnpm --dir ui build</code>, then restart the UI.</p></html>"
        )

    return app


def serve(
    db: Path,
    host: str,
    port: int,
    *,
    open_browser: bool,
    ingest_token: str | None = None,
) -> None:
    browser_host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(host, host)
    authority = f"[{browser_host}]" if ":" in browser_host else browser_host

    class UIServer(uvicorn.Server):
        async def startup(self, sockets=None):
            await super().startup(sockets=sockets)
            if self.started and open_browser:
                Thread(
                    target=webbrowser.open,
                    args=(f"http://{authority}:{port}/",),
                    daemon=True,
                ).start()

    UIServer(
        uvicorn.Config(create_app(db, ingest_token=ingest_token), host=host, port=port)
    ).run()
