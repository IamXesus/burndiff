"""Serve the local API and the bundled frontend."""

import webbrowser
from contextlib import asynccontextmanager, closing
from pathlib import Path
from threading import Thread

import uvicorn
from fastapi import FastAPI
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles

from burndiff.ir.db import connect

from .api import router

STATIC = Path(__file__).with_name("static")


def create_app(db: Path, *, ingest_token: str | None = None) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        # Initialize an empty database before serving read snapshots.
        with closing(connect(db)):
            pass
        yield

    app = FastAPI(title="burndiff", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.db = db
    app.include_router(router)
    if ingest_token:
        from .ingest import ingest_router

        app.include_router(ingest_router(db, ingest_token))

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
