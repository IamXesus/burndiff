import asyncio
import gc
import gzip
import json
import logging
import socket
import weakref
from contextlib import asynccontextmanager, closing
from urllib.parse import quote

import httpx
import pytest
import uvicorn
import zstandard
from typer.testing import CliRunner

from burndiff.cli import app as cli
from burndiff.ir.db import connect
from burndiff.proxy.capture import (
    REQUEST_LIMIT,
    SSE,
    TEE_LIMIT,
    ResponseCapture,
    _UsageEvent,
    _Zstd,
)
from burndiff.proxy.server import create_app

CHAT = "/v1/chat/completions"
MESSAGES = "/t/flow=kandev,ver=v12,stage=plan,run=task-42/v1/messages"
GEMINI = "/v1beta/models/gemini-2.5-flash:streamGenerateContent"


class Stream(httpx.AsyncByteStream):
    def __init__(self, chunks):
        self.chunks = chunks

    async def __aiter__(self):
        for chunk in self.chunks:
            yield chunk


def _sse(event):
    return b"data: " + json.dumps(event).encode() + b"\n\n"


@asynccontextmanager
async def _proxy(db, upstream, base="http://upstream.test"):
    app = create_app(db, base, transport=httpx.MockTransport(upstream))
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://proxy.test"
        ) as client,
    ):
        yield client


@asynccontextmanager
async def _serve(app):
    server = uvicorn.Server(uvicorn.Config(app, access_log=False, log_config=None))
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        job = asyncio.create_task(server.serve(sockets=[listener]))
        try:
            async with asyncio.timeout(5):
                while not server.started:
                    await asyncio.sleep(0.005)
            yield f"http://127.0.0.1:{listener.getsockname()[1]}"
        finally:
            server.should_exit = True
            await asyncio.wait_for(job, 5)


def _rows(db):
    with closing(connect(db)) as conn:
        return [dict(row) for row in conn.execute("SELECT * FROM turns ORDER BY id")]


@pytest.mark.asyncio
async def test_real_wire_gzip_sse_forwards_first_bytes_before_upstream_finishes(
    tmp_path,
):
    db = tmp_path / "trace.db"
    advance = asyncio.Event()
    usage = {
        "prompt_tokens": 4096,
        "completion_tokens": 12,
        "prompt_tokens_details": {"cached_tokens": 2048},
    }
    first = gzip.compress(_sse({"choices": [{"delta": {"content": "first"}}]}))
    tail = gzip.compress(_sse({"choices": [], "usage": usage}))
    raw_request = b'{"model":"gpt-4.1", "stream":true}'

    async def upstream(scope, receive, send):
        assert scope["path"] == CHAT
        body = bytearray()
        while True:
            message = await receive()
            body.extend(message["body"])
            if not message.get("more_body"):
                break
        assert body == raw_request
        await send(
            {
                "type": "http.response.start",
                "status": 200,
                "headers": [
                    (b"content-type", b"text/event-stream"),
                    (b"content-encoding", b"gzip"),
                    (b"connection", b"x-upstream-hop"),
                    (b"x-upstream-hop", b"hide"),
                    (b"set-cookie", b"a=1"),
                    (b"set-cookie", b"b=2"),
                ],
            }
        )
        await send({"type": "http.response.body", "body": first, "more_body": True})
        await advance.wait()
        await send({"type": "http.response.body", "body": tail, "more_body": False})

    async with (
        _serve(upstream) as origin,
        _serve(create_app(db, origin)) as proxy,
        httpx.AsyncClient(base_url=proxy) as client,
    ):
        try:
            async with client.stream("POST", CHAT, content=raw_request) as response:
                assert response.status_code == 200
                assert response.headers["content-encoding"] == "gzip"
                assert "x-upstream-hop" not in response.headers
                assert response.headers.get_list("set-cookie") == ["a=1", "b=2"]
                chunks = response.aiter_raw()
                prefix = bytearray()
                async with asyncio.timeout(2):
                    while len(prefix) < len(first):
                        prefix.extend(await anext(chunks))
                assert prefix == first
                assert not db.exists()
                advance.set()
                assert (
                    prefix + b"".join([part async for part in chunks]) == first + tail
                )
        finally:
            advance.set()
    (turn,) = _rows(db)
    assert (
        turn["input_tokens"],
        turn["cached_read_tokens"],
        turn["output_tokens"],
    ) == (
        4096,
        2048,
        12,
    )
    assert turn["cost_usd"] == pytest.approx((2048 * 2 + 2048 * 0.5 + 12 * 8) / 1e6)


@pytest.mark.parametrize("event_stream", [True, False])
@pytest.mark.asyncio
async def test_large_response_keeps_tail_and_only_sse_yields_usage(
    tmp_path, event_stream
):
    db = tmp_path / "large.db"
    counts = {"prompt_tokens": 2000, "completion_tokens": 15}
    if event_stream:
        # A single large event is followed by a separate final usage frame.
        chunks = [
            b'data: {"ignored":"',
            b"x" * (TEE_LIMIT + 50),
            b'"}\n\n',
            _sse({"usage": counts}),
        ]
    else:
        chunks = [
            b'{"ignored":"',
            b"x" * (TEE_LIMIT + 50),
            b'","usage":' + json.dumps(counts).encode() + b"}",
        ]

    async def upstream(request):
        headers = {
            "content-type": "text/event-stream" if event_stream else "application/json"
        }
        data = json.loads(await request.aread())
        if len(data["messages"]) == 2:
            baseline = json.dumps(
                {"usage": {**counts, "prompt_tokens_details": {"cached_tokens": 1500}}}
            ).encode()
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                stream=Stream([baseline]),
            )
        return httpx.Response(200, headers=headers, stream=Stream(chunks))

    async with _proxy(db, upstream) as client:
        history = [_message("user", "u1")]
        seed = await client.post(
            CHAT,
            json={"model": "gpt-4.1", "messages": [_message("system", "s1"), *history]},
        )
        response = await client.post(
            CHAT,
            json={
                "model": "gpt-4.1",
                "messages": [
                    _message("system", "s2"),
                    *history,
                    _message("user", "u2"),
                ],
            },
        )
    assert seed.status_code == response.status_code == 200
    assert response.content == b"".join(chunks)
    previous, turn = _rows(db)
    assert previous["cached_read_tokens"] == 1500
    assert turn["session_id"] == previous["session_id"]
    assert turn["usage_source"] == ("provider" if event_stream else "truncated")
    assert turn["input_tokens"] == (2000 if event_stream else 0)
    assert turn["output_tokens"] == (15 if event_stream else 0)
    assert json.loads(turn["meta_json"])["response_truncated"]
    assert turn["cache_bust_confirmed"] == int(event_stream)
    assert turn["cache_bust_reason"] == (
        "system_changed" if event_stream else "prefix_drift_unconfirmed"
    )
    if not event_stream:
        assert turn["cache_bust_wasted_tokens"] is turn["cache_bust_cost_usd"] is None


@pytest.mark.asyncio
async def test_request_over_archive_cap_passes_upstream_in_full(tmp_path):
    db = tmp_path / "request.db"
    body = b'{"messages":[{"role":"user","content":"' + b"x" * REQUEST_LIMIT + b'"}]}'

    async def upstream(request):
        assert await request.aread() == body
        return httpx.Response(
            200,
            stream=Stream([b'{"usage":{"prompt_tokens":20,"completion_tokens":1}}']),
        )

    async with _proxy(db, upstream) as client:
        assert (await client.post(CHAT, content=body)).status_code == 200
    (turn,) = _rows(db)
    assert turn["req_blob_id"] is None
    assert json.loads(turn["meta_json"])["request_truncated"]


@pytest.mark.parametrize("result", [200, 500, "connect"])
@pytest.mark.asyncio
async def test_credentials_pass_upstream_and_are_absent_from_sqlite_and_all_logs(
    tmp_path, caplog, result
):
    db = tmp_path / "secrets.db"
    key = "synthetic+query-secret/and-more"
    header_key = "synthetic-google-secret"
    auth = "Basic synthetic-authorization"
    raw_query = ("alt=sse&key=" + quote(key, safe="") + "&keep=a%2Bb").encode()
    path = "/mock" + GEMINI.replace(":", "%3A")
    request_json = {
        "model": "gemini-2.5-flash",
        "contents": [
            {"role": "user", "parts": [{"text": key + " " + header_key + " " + auth}]}
        ],
    }
    body = _sse({"echo": request_json, "usageMetadata": {"promptTokenCount": 17}})
    caplog.set_level(logging.INFO)

    async def upstream(request):
        assert request.url.raw_path == path.encode() + b"?" + raw_query
        assert request.headers["authorization"] == auth
        assert request.headers["x-goog-api-key"] == header_key
        assert request.headers.get("x-burndiff-stage") is None
        assert "x-request-hop" not in request.headers
        assert json.loads(await request.aread()) == request_json
        for name in (
            "uvicorn.access",
            "httpx",
            "httpcore",
            "burndiff.test",
            "uvicorn.error",
        ):
            logging.getLogger(name).warning(
                "upstream %s echoed %s %s", request.url, header_key, auth
            )
        try:
            raise ValueError(f"{key} {header_key} {auth}")
        except ValueError:
            logging.getLogger("uvicorn.error").exception(
                "synthetic upstream diagnostic"
            )
        if result == "connect":
            raise httpx.ConnectError(f"failed {request.url} {auth}", request=request)
        return httpx.Response(
            result, headers={"content-type": "text/event-stream"}, stream=Stream([body])
        )

    async with _proxy(db, upstream, "http://upstream.test/mock/") as client:
        response = await client.post(
            GEMINI.replace(":", "%3A") + "?" + raw_query.decode(),
            json=request_json,
            headers={
                "Authorization": auth,
                "x-goog-api-key": header_key,
                "X-BurnDiff-Stage": "test",
                "Connection": "x-request-hop",
                "X-Request-Hop": "hide",
            },
        )
    evidence = caplog.text.encode()
    assert "synthetic upstream diagnostic" in caplog.text
    if result == "connect":
        assert response.status_code == 502
        assert response.text == "Upstream connection failed"
        assert not db.exists()
    else:
        assert response.status_code == result
        assert response.content == body
        with closing(connect(db)) as conn:
            evidence += "\n".join(conn.iterdump()).encode()
            decompressor = zstandard.ZstdDecompressor()
            evidence += b"\n".join(
                decompressor.decompress(row[0])
                for row in conn.execute("SELECT zstd_payload FROM blobs")
            )
            assert conn.execute("SELECT count(*) FROM blocks").fetchone()[0] == 2
        assert b"[REDACTED]" in evidence
    for secret in (
        key,
        quote(key, safe=""),
        header_key,
        auth,
        "synthetic-authorization",
    ):
        assert secret.encode() not in evidence


@pytest.mark.asyncio
async def test_ingest_failure_cannot_change_client_stream(
    tmp_path, caplog, monkeypatch
):
    from burndiff.ir.repo import Repository

    db = tmp_path / "rollback.db"
    body = _sse({"usage": {"prompt_tokens": 2048}})

    async def upstream(request):
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Stream([body])
        )

    def fail(self, run_id, rows):
        self.conn.execute("SELECT * FROM nonexistent_storage")

    monkeypatch.setattr(Repository, "_write_prepared_turns", fail)
    async with _proxy(db, upstream) as client:
        response = await client.post(CHAT, json={"model": "gpt-4.1"})
    assert response.status_code == 200
    assert response.content == body
    assert "Could not save proxy trace" in caplog.text
    with closing(connect(db)) as conn:
        for table in ("runs", "sessions", "turns", "blocks", "blobs", "dirty_runs"):
            assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def _message(role, content):
    return {"role": role, "content": content}


@pytest.mark.asyncio
async def test_anthropic_lineage_isolates_parallel_runs_and_skips_tied_prefixes(
    tmp_path,
):
    db = tmp_path / "lineage.db"
    a1, a2, b1, b2 = [asyncio.Event() for _ in range(4)]
    ready = {name: asyncio.Event() for name in ("A1", "A2", "B1", "B2")}
    release = {"A1": a1, "A2": a2, "B1": b1, "B2": b2}

    async def upstream(request):
        assert request.url.path == "/v1/messages"
        assert "x-burndiff-stage" not in request.headers
        data = json.loads(await request.aread())
        name = data["test_name"]
        if name in ready:
            ready[name].set()
            await release[name].wait()
        counts = {"input_tokens": 20_000, "cache_read_input_tokens": 0}
        if name.endswith("1") or name == "duplicate":
            counts["cache_creation_input_tokens"] = 8000
        elif name == "B2":
            counts["cache_read_input_tokens"] = 8000
        events = [
            {"type": "message_start", "message": {"id": name, "usage": counts}},
            {"type": "message_delta", "usage": {"output_tokens": 30}},
        ]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=Stream([_sse(event) for event in events]),
        )

    u1, x1 = _message("user", "u1"), _message("user", "x1")
    a_history = [u1, _message("assistant", "a1"), _message("user", "u2")]
    b_history = [x1, _message("assistant", "b1"), _message("user", "x2")]
    async with _proxy(db, upstream) as client:

        async def submit(name, system, messages, tools=None):
            data = {
                "test_name": name,
                "model": "claude-sonnet-4-20250514",
                "system": system,
                "messages": messages,
            }
            if tools:
                data["tools"] = tools
            return await client.post(
                MESSAGES, json=data, headers={"X-BurnDiff-Stage": "dev"}
            )

        async with asyncio.TaskGroup() as group:
            requests = {
                "A1": group.create_task(submit("A1", "s1", [u1])),
                "B1": group.create_task(submit("B1", "s1", [x1])),
                "A2": group.create_task(submit("A2", "s2", a_history)),
                "B2": group.create_task(submit("B2", "s1", b_history)),
            }
            async with asyncio.timeout(5):
                for event in ready.values():
                    await event.wait()
                for name in ("B1", "A1", "B2", "A2"):
                    release[name].set()
                    assert (await requests[name]).status_code == 200

        records = {row["source_turn_id"]: row for row in _rows(db)}
        snapshots = {name: json.loads(row["meta_json"])["config_v1"] for name, row in records.items()}
        assert snapshots["A1"] == snapshots["B2"]
        assert snapshots["A1"]["instructions"] != snapshots["A2"]["instructions"]
        assert len({row["session_id"] for row in records.values()}) == 2
        for first, last in (("A1", "A2"), ("B1", "B2")):
            assert records[first]["session_id"] == records[last]["session_id"]
            assert (
                json.loads(records[last]["meta_json"])["previous_turn_id"]
                == records[first]["id"]
            )
        assert records["B2"]["cache_bust_confirmed"] == 0
        assert records["B2"]["cache_bust_reason"] is None
        assert records["A1"]["input_tokens"] == 28_000
        assert records["A2"]["cache_bust_confirmed"] == 1
        assert records["A2"]["cache_bust_reason"] == "system_changed"
        assert records["A2"]["cache_bust_jsonpath"] == "system[0]"
        assert records["A2"]["cache_bust_wasted_tokens"] == 8000
        assert '-    "s1"\n+    "s2"\n' in records["A2"]["cache_bust_diff"]
        assert json.loads(records["A2"]["meta_json"])["tags"] == {
            "flow": "kandev",
            "ver": "v12",
            "stage": "plan",
            "run": "task-42",
        }

        edited = [u1, _message("assistant", "a1 edited"), _message("user", "u2")]
        assert (await submit("A3", "s3", edited)).status_code == 200
        revision = _rows(db)[-1]
        assert revision["source_turn_id"] == "A3"
        assert revision["session_id"] == records["A1"]["session_id"]
        assert revision["turn_index"] == records["A2"]["turn_index"] + 1
        assert (
            json.loads(revision["meta_json"])["previous_turn_id"] == records["A1"]["id"]
        )
        assert revision["cache_bust_wasted_tokens"] == 8000
        assert '-    "s1"\n+    "s3"\n' in revision["cache_bust_diff"]

        # Equal-length roots are independent, even when their message bytes match.
        await submit("duplicate", "s3", [u1], [{"name": "new"}])
        await submit("ambiguous", "s4", [u1, _message("user", "new branch")])
    ambiguous = _rows(db)[-1]
    assert ambiguous["cache_bust_confirmed"] == 0
    assert ambiguous["cache_bust_reason"] is None
    assert ambiguous["turn_index"] == 0
    assert json.loads(ambiguous["meta_json"])["lineage_ambiguous"] is True


@pytest.mark.asyncio
async def test_responses_previous_id_and_explicit_session_precede_prefix_matching(
    tmp_path,
):
    db = tmp_path / "response-chain.db"

    async def upstream(request):
        data = json.loads(await request.aread())
        counts = {
            "input_tokens": 4000,
            "input_tokens_details": {"cached_tokens": data["cached"]},
        }
        result = {
            "type": "response.completed",
            "response": {"id": data["test_id"], "usage": counts},
        }
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            stream=Stream([_sse(result)]),
        )

    async with _proxy(db, upstream) as client:

        async def submit(id_, cached, value, previous=None, session=None):
            data = {
                "test_id": id_,
                "input": value,
                "cached": cached,
                "model": "gpt-4.1",
            }
            if previous:
                data["previous_response_id"] = previous
            headers = {"X-BurnDiff-Session": session} if session else {}
            await client.post("/v1/responses", json=data, headers=headers)

        await submit("resp_a", 2048, [_message("user", "a")])
        await submit("resp_b", 2048, [_message("user", "b")], session="explicit")
        await submit(
            "resp_c",
            0,
            [_message("user", "b"), _message("user", "c")],
            previous="resp_a",
        )
        await submit(
            "resp_d", 0, "no common history", previous="resp_a", session="explicit"
        )
        await submit("resp_e", 0, "branch from a", previous="resp_a")
    a, b, c, d, e = _rows(db)
    assert a["session_id"] == c["session_id"]
    assert c["cache_bust_confirmed"] == 1
    assert c["cache_bust_reason"] == "prefix_unavailable"
    assert c["cache_bust_diff"] is c["cache_bust_jsonpath"] is None
    assert b["session_id"] == d["session_id"]
    assert json.loads(d["meta_json"])["previous_turn_id"] == b["id"]
    assert e["session_id"] == a["session_id"]
    assert e["turn_index"] == c["turn_index"] + 1
    assert json.loads(e["meta_json"])["previous_turn_id"] == a["id"]


def test_import_cli_calculates_prices_and_adjacent_transcript_cache_diff(tmp_path):
    db = tmp_path / "import.db"
    transcript = tmp_path / "claude.jsonl"

    def record(id_, cached, sidechain=False):
        return {
            "type": "assistant",
            "sessionId": "s1",
            "isSidechain": sidechain,
            "message": {
                "id": id_,
                "model": "claude-sonnet-4-20250514",
                "content": [{"type": "text", "text": "synthetic response"}],
                "usage": {
                    "input_tokens": 2000,
                    "output_tokens": 10,
                    "cache_read_input_tokens": cached,
                },
            },
        }

    records = [record("first", 2048), record("side", 4096, True), record("second", 0)]
    records[0]["message"]["usage"].update(
        {
            "cache_creation_input_tokens": 500,
            "cache_creation": {"ephemeral_1h_input_tokens": 500},
        }
    )
    transcript.write_text("".join(json.dumps(item) + "\n" for item in records))
    runner = CliRunner()
    args = ["import", str(transcript), "--format", "claude", "--db", str(db)]
    assert runner.invoke(cli, args).exit_code == 0
    assert runner.invoke(cli, args).exit_code == 0
    turns = {row["source_turn_id"]: row for row in _rows(db)}
    assert set(turns) == {"first", "side", "second"}
    first, side, second = (turns[key] for key in ("first", "side", "second"))
    assert first["session_id"] == second["session_id"] != side["session_id"]
    assert side["cache_bust_confirmed"] == 0
    assert second["cache_bust_confirmed"] == 1
    assert second["cache_bust_reason"] == "prefix_unavailable"
    assert second["cache_bust_wasted_tokens"] == 2548
    assert first["cost_usd"] == pytest.approx(
        (2000 * 3 + 2048 * 0.3 + 500 * 6 + 10 * 15) / 1e6
    )
    assert second["cache_bust_jsonpath"] is second["cache_bust_diff"] is None
    assert second["cost_usd"] == pytest.approx(0.00615)


@pytest.mark.asyncio
async def test_chat_estimate_and_scrubbed_request_blob_stays_valid_json(
    tmp_path, monkeypatch
):
    from burndiff.ir import tokens

    db = tmp_path / "offline.db"
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", "")
    tokens._encoding.cache_clear()
    request = {
        "model": "gpt-4.1",
        "stream": True,
        "messages": [
            {"role": "user", "content": "Authorization: synthetic-inline-secret"},
        ],
    }

    async def upstream(exchange):
        assert json.loads(await exchange.aread()) == request
        body = _sse(
            {"choices": [{"index": 0, "delta": {"content": "abcdefghijklmnop"}}]}
        )
        return httpx.Response(
            200, headers={"content-type": "text/event-stream"}, stream=Stream([body])
        )

    try:
        async with _proxy(db, upstream) as client:
            response = await client.post(CHAT, json=request)
        assert response.status_code == 200
        (turn,) = _rows(db)
        assert turn["usage_source"] == "estimated"
        assert turn["output_tokens"] == 4
        assert turn["input_tokens"] == len(request["messages"][0]["content"]) // 4
        with closing(connect(db)) as conn:
            payload = conn.execute(
                "SELECT zstd_payload FROM blobs WHERE id = ?", (turn["req_blob_id"],)
            ).fetchone()[0]
        archived = json.loads(zstandard.ZstdDecompressor().decompress(payload))
        assert archived["messages"][0]["content"] == "Authorization: [REDACTED]"
    finally:
        tokens._encoding.cache_clear()


def test_proxy_cli_passes_default_listen_db_and_environment_upstream(
    tmp_path, monkeypatch
):
    from burndiff.proxy import server

    db = tmp_path / "cli.db"
    calls = []

    def launch(app, **options):
        calls.append((app, options))

    monkeypatch.setenv("BURNDIFF_DB_PATH", str(db))
    monkeypatch.setenv("BURNDIFF_UPSTREAM", "http://127.0.0.1:12345/mock")
    config = []
    create = server.create_app

    def create_recorded(db, upstream):
        config.append((db, upstream))
        return create(db, upstream)

    monkeypatch.setattr(server, "create_app", create_recorded)
    monkeypatch.setattr(server.uvicorn, "run", launch)
    result = CliRunner().invoke(cli, ["proxy"])
    assert result.exit_code == 0
    assert config == [(db, "http://127.0.0.1:12345/mock")]
    ((_, options),) = calls
    assert (options["host"], options["port"], options["access_log"]) == (
        "127.0.0.1",
        8787,
        False,
    )
    assert options["log_config"]["filters"]["credentials"]["()"] is server.ScrubLogs


@pytest.mark.asyncio
async def test_kandev_luna_has_own_cache_session_and_compaction_keeps_thread(tmp_path):
    db = tmp_path / "classification.db"

    async def upstream(request):
        body = json.loads(await request.aread())
        return httpx.Response(
            200,
            stream=Stream(
                [
                    json.dumps(
                        {
                            "id": body["test_id"],
                            "model": body["model"],
                            "usage": {
                                "input_tokens": 4000,
                                "input_tokens_details": {
                                    "cached_tokens": body["cached"]
                                },
                            },
                        }
                    ).encode()
                ]
            ),
        )

    def history(count):
        return [_message("user", f"input {number}") for number in range(count)]

    kandev = _message(
        "user",
        "Kandev Task ID: c1ed\nKandev Session ID: b32a\n"
        "<!-- /workflow-instructions -->\n[SPEC — DEFINE]\nЗаголовок задачи",
    )
    async with _proxy(db, upstream) as client:
        for response, key, model, input_, cached, window in [
            ("resp_main", "main", "gpt-6.2-sol", [kandev], 2048, "main:1"),
            ("resp_luna", "luna", "gpt-5.6-luna", [kandev], 0, "luna:1"),
            (
                "resp_title",
                "main",
                "gpt-6.2-sol",
                [
                    kandev,
                    {
                        "type": "function_call",
                        "name": "mcp__kandev__update_task_kandev",
                        "arguments": '{"task_id":"self","title":"Уточнённый заголовок"}',
                    },
                ],
                2048,
                "main:1",
            ),
            ("resp_old", "01a1c04c", "gpt-6.2-sol", history(161), 2048, "01a1c04c:55"),
            ("resp_compact", "01a1c04c", "gpt-6.2-sol", history(14), 0, "01a1c04c:56"),
            (
                "resp_retry_a",
                "01a1c04c",
                "gpt-6.2-sol",
                history(68),
                2048,
                "01a1c04c:56",
            ),
            (
                "resp_retry_b",
                "01a1c04c",
                "gpt-6.2-sol",
                history(68),
                2048,
                "01a1c04c:56",
            ),
            ("resp_new", "main", "gpt-6.2-sol", history(14), 2048, "main:2"),
        ]:
            result = await client.post(
                "/v1/responses",
                headers={"x-codex-window-id": window},
                json={
                    "test_id": response,
                    "model": model,
                    "input": input_,
                    "prompt_cache_key": key,
                    "cached": cached,
                },
            )
            assert result.status_code == 200
    with closing(connect(db, read_only=True)) as conn:
        rows = conn.execute(
            """
            SELECT r.source_key, r.label, s.source_session_id, s.is_sidechain,
                   t.turn_index, t.is_compaction, t.cache_bust_confirmed,
                   json_extract(t.meta_json, '$.tags.stage') AS stage
            FROM turns t JOIN sessions s ON s.id = t.session_id JOIN runs r ON r.id = s.run_id
            ORDER BY t.id
            """
        ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("kandev:c1ed", "Уточнённый заголовок", "pck:main", 0, 0, 0, 0, "spec"),
        ("kandev:c1ed", "Уточнённый заголовок", "pck:luna", 1, 0, 0, 0, "spec"),
        ("kandev:c1ed", "Уточнённый заголовок", "pck:main", 0, 1, 0, 0, "spec"),
        ("thread:01a1c04c", "thread:01a1c04c", "pck:01a1c04c", 0, 0, 0, 0, "default"),
        ("thread:01a1c04c", "thread:01a1c04c", "pck:01a1c04c", 0, 1, 1, 1, "default"),
        ("thread:01a1c04c", "thread:01a1c04c", "pck:01a1c04c", 0, 2, 0, 0, "default"),
        ("thread:01a1c04c", "thread:01a1c04c", "pck:01a1c04c", 0, 3, 0, 0, "default"),
        ("kandev:c1ed", "Уточнённый заголовок", "pck:main", 0, 2, 1, 0, "spec"),
    ]


def test_capture_releases_c_extension_objects_without_cycles():
    events = []
    sse = SSE(events.append, usage_only=True)
    for index in range(100):
        sse.feed(_sse({"type": "response.output_text.delta", "delta": f"chunk {index}"}))
    sse.feed(b"data: {not-json\n\n")
    sse.feed(b'data: {"type":"response.completed","response":{"id":"r1","usage":{"input_tokens":10}}}\n\n')
    sse.feed(b'data: {"truncated":')
    event_ref = weakref.ref(sse.event)
    del sse
    assert event_ref() is None
    assert events[-1]["response"]["usage"]["input_tokens"] == 10

    payload = _sse(
        {
            "type": "response.completed",
            "response": {"id": "resp_zstd", "model": "gpt-5", "usage": {"input_tokens": 5}},
        }
    )
    refs = []
    for encoding, raw in (
        ("", payload),
        ("gzip", gzip.compress(payload)),
        ("zstd", zstandard.ZstdCompressor().compress(payload)),
    ):
        capture = ResponseCapture("openai_responses", encoding, True)
        capture.feed(raw)
        assert capture.usage.response_id == "resp_zstd"
        refs.append(weakref.ref(capture))
        refs.extend(weakref.ref(decoder) for decoder in capture.decoder.decoders)
        del capture

    gc.collect()
    assert all(ref() is None for ref in refs)
    assert not any(isinstance(obj, (_UsageEvent, _Zstd)) for obj in gc.get_objects())
