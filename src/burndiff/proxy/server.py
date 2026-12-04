"""Forward provider calls and archive completed exchanges."""

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qsl, unquote_to_bytes

import httpx
import uvicorn
from anyio import CancelScope
from fastapi import FastAPI, Request
from starlette.background import BackgroundTask
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect
from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from .capture import REQUEST_LIMIT, BoundedBytes, ResponseCapture
from .ingest import ingest
from .providers import route
from .secrets import ScrubLogs, active_secrets, configure_logging, credentials
from .tagger import parse_tags

LOG = logging.getLogger("uvicorn.error.burndiff")
TIMEOUT = httpx.Timeout(connect=15, read=None, write=30, pool=15)
_HOP_BY_HOP = {
    b"connection",
    b"keep-alive",
    b"proxy-authenticate",
    b"proxy-authorization",
    b"proxy-connection",
    b"te",
    b"trailer",
    b"transfer-encoding",
    b"upgrade",
}


def _end_to_end(headers: list[tuple[bytes, bytes]]) -> list[tuple[bytes, bytes]]:
    excluded = _HOP_BY_HOP | {
        token.strip().lower()
        for name, value in headers
        if name.lower() == b"connection"
        for token in value.split(b",")
    }
    return [
        (name.lower(), value) for name, value in headers if name.lower() not in excluded
    ]


class _UpstreamResponse(StreamingResponse):
    def __init__(
        self,
        upstream: httpx.Response,
        content: AsyncIterator[bytes],
        background: BackgroundTask,
        secrets: tuple[str, ...],
    ):
        super().__init__(
            content, status_code=upstream.status_code, background=background
        )
        self.raw_headers = _end_to_end(upstream.headers.raw)
        self.upstream = upstream
        self.secrets = secrets

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        token = active_secrets.set(self.secrets)
        try:
            await super().__call__(scope, receive, send)
        finally:
            try:
                with CancelScope(shield=True):
                    await self.upstream.aclose()
            finally:
                active_secrets.reset(token)


def _base_url(value: str | None) -> httpx.URL | None:
    if value is None:
        return None
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        raise ValueError("Invalid upstream URL") from None
    if (
        url.scheme not in {"http", "https"}
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise ValueError(
            "Upstream must be an HTTP(S) base URL without credentials, query or fragment"
        )
    return url


def create_app(
    db: Path,
    upstream: str | None = None,
    *,
    transport: httpx.AsyncBaseTransport | None = None,
) -> FastAPI:
    override = _base_url(upstream)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_logging()
        app.state.ingest_lock = asyncio.Lock()
        async with httpx.AsyncClient(
            timeout=TIMEOUT, transport=transport, trust_env=False
        ) as client:
            app.state.client = client
            yield

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/{path:path}")
    async def forward(request: Request) -> Response:
        query = request.scope["query_string"]
        raw_path = request.scope.get("raw_path") or request.url.path.encode()
        secrets = credentials(request.headers.raw, query)
        token = active_secrets.set(secrets)
        try:
            return await _forward(request, raw_path, query, secrets)
        finally:
            active_secrets.reset(token)

    async def _forward(
        request: Request, raw_path: bytes, query: bytes, secrets: tuple[str, ...]
    ) -> Response:
        timestamp = datetime.now(UTC)
        try:
            path, headers, tags, explicit_keys = parse_tags(
                raw_path, request.headers.raw
            )
            provider_route = route(unquote_to_bytes(path).decode("utf-8"))
        except (ValueError, UnicodeError):
            return Response("Invalid tagged route", status_code=400)
        if provider_route is None:
            return Response("Unknown provider route", status_code=404)
        provider, origin, model = provider_route
        base = override or httpx.URL(origin)
        target = base.copy_with(
            raw_path=base.raw_path.rstrip(b"/")
            + path
            + (b"?" + query if query else b"")
        )
        headers = [
            (key, value) for key, value in _end_to_end(headers) if key != b"host"
        ]
        request_body = BoundedBytes(REQUEST_LIMIT)

        async def upload() -> AsyncIterator[bytes]:
            async for chunk in request.stream():
                if chunk:
                    request_body.add(chunk)
                    yield chunk

        try:
            exchange = httpx.Request(
                request.method, target, headers=headers, content=upload()
            )
            upstream_response = await app.state.client.send(exchange, stream=True)
        except ClientDisconnect:
            return Response(status_code=499)
        except (httpx.HTTPError, httpx.InvalidURL):
            LOG.warning("Upstream connection failed for %s", provider)
            return Response("Upstream connection failed", status_code=502)

        status = upstream_response.status_code
        LOG.info("POST %s completed upstream headers with HTTP %d", provider, status)
        media_type = (
            upstream_response.headers.get("content-type", "")
            .partition(";")[0]
            .strip()
            .lower()
        )
        event_stream = media_type == "text/event-stream" or (
            not media_type
            and provider == "gemini"
            and 200 <= status < 300
            and ("alt", "sse") in parse_qsl(query.decode("ascii", "replace"))
        )
        capture = ResponseCapture(
            provider,
            upstream_response.headers.get("content-encoding", ""),
            event_stream,
        )

        async def stream() -> AsyncIterator[bytes]:
            try:
                async for raw in upstream_response.aiter_raw():
                    yield raw
                    if not capture.decoder.failed:
                        try:
                            capture.feed(raw)
                        except Exception:  # noqa: BLE001 - analytics must not affect the client
                            capture.decoder.failed = True
                            LOG.warning(
                                "Could not inspect upstream response for %s", provider
                            )
            except httpx.HTTPError:
                LOG.warning("Upstream stream interrupted for %s", provider)
                raise RuntimeError("Upstream stream interrupted") from None

        async def finish() -> None:
            try:
                # Queue in response completion order before entering the worker pool.
                async with app.state.ingest_lock:
                    await run_in_threadpool(
                        ingest,
                        db,
                        provider,
                        model,
                        timestamp,
                        tags,
                        status,
                        request_body,
                        request.headers.get("content-encoding", ""),
                        capture,
                        secrets,
                        explicit_keys,
                        request.headers.get("x-codex-window-id"),
                    )
            except Exception:  # noqa: BLE001 - analytics must not affect the client
                LOG.warning("Could not save proxy trace for %s", provider)

        return _UpstreamResponse(
            upstream_response, stream(), BackgroundTask(finish), secrets
        )

    return app


def serve(db: Path, host: str, port: int, upstream: str | None) -> None:
    config = deepcopy(uvicorn.config.LOGGING_CONFIG)
    config["filters"] = {"credentials": {"()": ScrubLogs}}
    for handler in config["handlers"].values():
        handler["filters"] = ["credentials"]
    uvicorn.run(
        create_app(db, upstream),
        host=host,
        port=port,
        access_log=False,
        log_config=config,
    )
