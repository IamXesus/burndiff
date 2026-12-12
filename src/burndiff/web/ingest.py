"""Opt-in authenticated writes to the local trace store."""

import asyncio
import hmac
import sqlite3
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from pydantic import ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect

from burndiff.ir.db import connect
from burndiff.ir.outcomes import Snapshot
from burndiff.ir.repo import Repository
from burndiff.ir.watch_batch import MAX_INGEST_BYTES, WatchAck, WatchBatch


def ingest_router(db: Path, token: str, refresh: Callable[[], None]) -> APIRouter:
    router = APIRouter()
    lock = asyncio.Lock()
    expected = token.encode("utf-8")

    def commit(body: bytearray) -> WatchAck:
        batch = WatchBatch.model_validate_json(body)
        with closing(connect(db)) as conn:
            return Repository(conn).upsert_watch_batch(batch)

    async def read_body(request: Request) -> bytearray:
        scheme, _, supplied = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer" or not hmac.compare_digest(
            supplied.encode("utf-8"), expected
        ):
            raise HTTPException(
                401, "Invalid ingest token", {"WWW-Authenticate": "Bearer"}
            )

        body = bytearray()
        try:
            async for chunk in request.stream():
                if len(body) + len(chunk) > MAX_INGEST_BYTES:
                    raise HTTPException(413, "Ingest batch exceeds 8 MiB")
                body.extend(chunk)
        except ClientDisconnect:
            raise HTTPException(400, "Incomplete ingest batch") from None
        return body

    def store_metadata(body: bytearray):
        snapshot = Snapshot.model_validate_json(body)
        with closing(connect(db)) as conn:
            snapshot.save(conn)

    @router.post("/api/ingest/metadata")
    async def metadata(request: Request):
        body = await read_body(request)
        try:
            async with lock:
                await run_in_threadpool(store_metadata, body)
        except (ValidationError, RecursionError, UnicodeError):
            raise HTTPException(422, "Invalid metadata") from None
        except sqlite3.Error:
            raise HTTPException(503, "Ingest database unavailable") from None
        return {"accepted": True}

    @router.post("/api/ingest")
    async def ingest(request: Request) -> WatchAck:
        body = await read_body(request)

        try:
            async with lock:
                ack = await run_in_threadpool(commit, body)
        except (ValidationError, RecursionError, UnicodeError):
            raise HTTPException(422, "Invalid ingest batch") from None
        except sqlite3.Error:
            raise HTTPException(503, "Ingest database unavailable") from None
        refresh()
        return ack

    return router
