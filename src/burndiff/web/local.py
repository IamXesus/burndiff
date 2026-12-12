"""Consent-gated loopback mode. No remote ingest or external watcher process."""

import asyncio
import json
import socket
import sqlite3
import webbrowser
from contextlib import asynccontextmanager, closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Event, Thread

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, Field

from burndiff.analysis.live import LiveWindow
from burndiff.analysis.live import snapshot as live_snapshot
from burndiff.importers.base import Format
from burndiff.importers.watch import Watcher, _discover
from burndiff.ir.db import connect
from burndiff.ir.outcomes import Snapshot

from .app import create_app
from .storage import Action, Confirmation, Policy, Storage, StorageFull


class Selection(BaseModel):
    kandev: bool = Field(default=False, strict=True)
    sources: set[Format] = Field(min_length=1)
    days: int = Field(ge=1, le=3650, strict=True)
    policy: Policy | None = None


def local_app(root: Path, authority: str) -> FastAPI:
    db = root / "history.db"
    config = root / "consent.json"
    app = create_app(db)
    storage = Storage(db)
    app.state.local = True
    app.state.kandev = "off"
    lifespan = app.router.lifespan_context
    stop = Event()
    status = {"phase": "setup", "incomplete": False}
    worker = None

    def follow(selection: Selection, since: datetime):
        try:
            with closing(connect(db)) as conn:
                stat = db.stat()

                def deliver(batch, refs=None):
                    if stop.wait(0.05):
                        raise StorageFull
                    return storage.ingest(conn, batch, refs)

                watcher = Watcher(
                    root / "cursor.json",
                    f"{stat.st_dev}:{stat.st_ino}:{since}",
                    deliver,
                    follow=True,
                    since=since,
                    local_db=db,
                    local_send=deliver,
                    kandev=selection.kandev,
                )
                while not stop.is_set():
                    watcher.local_db = db if storage.policy.zero_copy and storage.policy.mode=='full' else None
                    incomplete = False
                    watcher.pairs.clear()
                    for kind in selection.sources:
                        if stop.is_set() or storage.paused(conn):
                            break
                        try:
                            if watcher.scan([], kind, stopped=stop.is_set):
                                app.state.schedule_refresh()
                        except StorageFull:
                            app.state.schedule_refresh()
                            break
                        except (OSError, sqlite3.Error, ValueError, OverflowError):
                            incomplete = True
                    if selection.kandev and storage.paused(conn):
                        app.state.kandev = "paused"
                    elif selection.kandev:
                        try:
                            snapshot = Snapshot.read(root / "kandev.json").matching(watcher.pairs)
                            snapshot.save(conn)
                            app.state.kandev = "readable" if snapshot.tasks else "unmatched"
                        except (OSError, ValueError, sqlite3.Error):
                            app.state.kandev = "disconnected"
                    try:
                        storage.maintain(conn)
                    except (ValueError,sqlite3.Error,OSError):
                        incomplete=True
                    status.update(
                        phase="ready",
                        incomplete=incomplete or bool(watcher.undated),
                        empty=conn.execute("SELECT 1 FROM turns LIMIT 1").fetchone() is None,
                    )
                    stop.wait(10)
        except (OSError, sqlite3.Error, ValueError, RuntimeError, TypeError, KeyError):
            status.update(phase="failed", incomplete=True)
            print(
                "Local watcher stopped. Check storage and restart burndiff.", flush=True
            )

    def start(selection: Selection, since: datetime):
        nonlocal worker
        status["phase"] = "scanning"
        worker = Thread(target=follow, args=(selection, since), name="burndiff-watch")
        worker.start()

    @asynccontextmanager
    async def supervised(app):
        async with lifespan(app):
            storage.initialize()
            if config.exists():
                saved = json.loads(config.read_text())
                start(
                    Selection.model_validate(saved),
                    datetime.fromisoformat(saved["since"]),
                )
            try:
                yield
            finally:
                stop.set()
                if worker:
                    await asyncio.to_thread(worker.join)

    app.router.lifespan_context = supervised

    @app.middleware("http")
    async def guard(request: Request, call_next):
        headers = request.headers
        origin = f"http://{authority}"
        if (
            headers.get("host") != authority
            or headers.get("origin", origin) != origin
            or headers.get("sec-fetch-site") in {"cross-site", "same-site"}
            or (request.method != "GET" and headers.get("origin") != origin)
        ):
            return Response(status_code=403)
        setup = status["phase"] == "setup"
        if request.url.path == "/" and setup != (request.url.query == "local=setup"):
            response = RedirectResponse("/?local=setup" if setup else "/")
        else:
            response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
        )
        response.headers["Cache-Control"] = "no-store"
        return response

    @app.get("/local/sources")
    def sources():
        counts = {}
        for kind in Format:
            if kind != Format.AUTO:
                try:
                    counts[kind] = sum(1 for _ in _discover([], kind))
                except OSError:
                    counts[kind] = None
        return counts

    @app.get("/local/status")
    def progress():
        return {**status, "policy": storage.policy}

    live_window = LiveWindow()

    @app.get("/local/live/{run_id}")
    def live(run_id: int, scope: str = "", cursor: str = ""):
        try:
            return live_snapshot(db, run_id, scope, cursor, window=live_window)
        except (LookupError, OverflowError):
            raise HTTPException(404, "Run unavailable") from None
        except sqlite3.Error:
            raise HTTPException(503, "Snapshot unavailable") from None

    @app.get("/local/storage")
    def preview():
        return storage.inspect()

    @app.post("/local/storage")
    def configure(policy: Policy):
        storage.save(policy)
        return storage.inspect()

    @app.post("/local/prune")
    def prune(confirmation: Confirmation):
        result = storage.inspect(confirmation)
        app.state.schedule_refresh()
        return result

    @app.post("/local/maintenance")
    def maintenance(action: Action):
        try:
            result = storage.action(action)
        except (ValueError, sqlite3.Error, OSError) as exc:
            raise HTTPException(409, "Storage operation failed") from exc
        if not action.dry_run:
            app.state.schedule_refresh()
        return result

    @app.get("/local/image/{part}")
    def image(part: int):
        import zstandard

        from burndiff.ir.packing import enabled

        with closing(connect(db, read_only=True)) as conn:
            row = (
                enabled(conn)
                and conn.execute(
                    "SELECT payload FROM storage_parts WHERE image=1 AND id=? AND raw_size<=8388608",
                    (part,),
                ).fetchone()
            )
            if not row:
                raise HTTPException(404)
            data = zstandard.ZstdDecompressor().decompress(row[0])
            if not data.startswith(
                (b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff", b"GIF8", b"RIFF")
            ):
                raise HTTPException(415)
            return Response(
                data,
                media_type="application/octet-stream",
                headers={"X-Content-Type-Options": "nosniff"},
            )

    @app.post("/local/consent")
    async def consent(selection: Selection):
        if Format.AUTO in selection.sources:
            raise HTTPException(422)
        if worker:
            raise HTTPException(409)
        since = datetime.now(UTC) - timedelta(days=selection.days)
        if selection.policy:
            storage.save(selection.policy)
        temp = config.with_suffix(".tmp")
        temp.write_text(
            json.dumps(
                {**selection.model_dump(mode="json", exclude={"policy"}), "since": since.isoformat()}
            )
        )
        temp.replace(config)
        start(selection, since)
        return status.copy()

    return app


def launch(*, open_browser: bool):
    root = Path.home() / ".burndiff/local"
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (
        closing(sqlite3.connect(root / "instance.db", timeout=0)) as lock,
        socket.socket() as sock,
    ):
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            print("burndiff is already running. See the first terminal for its URL.")
            return
        host = "127.0.0.1"
        try:
            sock.bind((host, 8788))
        except OSError:
            sock.bind((host, 0))
        authority = f"{host}:{sock.getsockname()[1]}"
        url = f"http://{authority}/"

        class LocalServer(uvicorn.Server):
            async def startup(self, sockets=None):
                await super().startup(sockets=sockets)
                if self.started:
                    print(f"Open {url} · Ctrl+C to stop", flush=True)
                    if open_browser:
                        Thread(target=webbrowser.open, args=(url,), daemon=True).start()

        LocalServer(uvicorn.Config(local_app(root, authority), access_log=False)).run(
            sockets=[sock]
        )
