import io
import json
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from burndiff.analysis import live
from burndiff.analysis.live import WINDOW, snapshot
from burndiff.ir.db import connect
from burndiff.ir.models import Block, Usage
from burndiff.ir.repo import Repository
from burndiff.ir.watch_batch import WatchBatch, WatchSession, WatchTurn
from burndiff.mcp import MAX_REQUEST, MAX_RESPONSE, serve
from burndiff.web.app import create_app
from burndiff.web.local import local_app


def batch(key="sample", count=3):
    return WatchBatch(
        source="codex",
        source_key=key,
        label="PRIVATE",
        session=WatchSession(source_session_id="PRIVATE"),
        turns=[
            WatchTurn(
                turn_index=index,
                provider="fixture",
                timestamp="2026-01-01T00:00:00Z",
                usage=Usage(
                    input_tokens=3000, cached_read_tokens=2000 if index < 2 else 0
                ),
                blocks=[
                    Block(
                        "tool_call", "PRIVATE", tool_name="PRIVATE", args={"PRIVATE": 1}
                    ),
                    Block("file_read", "PRIVATE", target_path="/PRIVATE"),
                ],
            )
            for index in range(count)
        ],
    )


def test_incremental_replay_and_reconnect(tmp_path):
    db = tmp_path / "history.db"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_watch_batch(batch(count=1))["run_id"]
        first = snapshot(db, run)
        assert first["warnings"] == {}
        repo.upsert_watch_batch(batch("other"))
        assert snapshot(db, run, first["scope"], first["cursor"]) == {}
        repo.upsert_watch_batch(batch())
        report = snapshot(db, run, first["scope"], first["cursor"])
        assert report["warnings"] == {
            "read": {"turn": 2, "count": 3},
            "retry": {"turn": 2, "count": 3},
            "cache": {"turn": 2, "lost": 2000},
        }
        assert "PRIVATE" not in json.dumps(report)
        assert repo.upsert_watch_batch(batch())["accepted_turns"] == 0
        assert snapshot(db, run, report["scope"], report["cursor"]) == {}
        assert snapshot(db, run) == report
        conn.execute("UPDATE runs SET source_key='replacement' WHERE id=?", (run,))
        conn.commit()
        with pytest.raises(LookupError):
            snapshot(db, run, report["scope"])


def test_only_new_or_extended_turns_are_read(tmp_path, monkeypatch):
    db = tmp_path / "history.db"
    window = live.LiveWindow()
    calls = []
    original = live._events

    def observed(conn, turn_id):
        calls.append(turn_id)
        return original(conn, turn_id)

    monkeypatch.setattr(live, "_events", observed)
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_watch_batch(batch(count=WINDOW))["run_id"]
        snapshot(db, run, window=window)
        calls.clear()
        events = batch(count=WINDOW + 1)
        repo.upsert_watch_batch(events)
        snapshot(db, run, window=window)
        assert len(calls) == 1 and len(window.events) == WINDOW
        events.turns[-1].blocks.append(
            Block("file_read", "PRIVATE", target_path="/PRIVATE")
        )
        repo.upsert_watch_batch(events)
        assert (
            snapshot(db, run, window=window)["warnings"]["read"]["count"] == WINDOW + 1
        )
        assert len(calls) == 2 and calls[0] == calls[1]
        assert "PRIVATE" not in repr(window.events)


def test_bounded_tail_and_missing_usage(tmp_path):
    db = tmp_path / "history.db"
    events = batch(count=WINDOW * 2)
    for turn in events.turns:
        turn.usage = Usage(source="estimated", input_tokens=100)
        turn.blocks = []
    with closing(connect(db)) as conn:
        run = Repository(conn).upsert_watch_batch(events)["run_id"]
    report = snapshot(db, run)
    assert report["burn"]["input"] == WINDOW * 100
    assert report["warnings"] == {}
    assert len(report["hotspots"]) == 5
    assert report["cache"] == {
        "provider_turns": 0,
        "cached_tokens": None,
        "drops": None,
    }


def test_local_only(tmp_path):
    db = tmp_path / "history.db"
    with closing(connect(db)) as conn:
        run = Repository(conn).upsert_watch_batch(batch())["run_id"]
    path = f"/local/live/{run}"
    assert TestClient(create_app(db)).get(path).status_code == 404
    client = TestClient(local_app(tmp_path, "testserver"))
    assert client.get(path, headers={"Origin": "http://other"}).status_code == 403
    assert client.get(path).json()["warnings"]["cache"]["lost"] == 2000


def test_stdio_scope_size_and_redaction(tmp_path):
    db = tmp_path / "history.db"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_watch_batch(batch())["run_id"]
        other = repo.upsert_watch_batch(batch("other", count=1))["run_id"]
        seq = conn.execute("SELECT dirty_seq FROM read_model_meta").fetchone()[0]
    requests = [
        {"id": 1, "method": "initialize"},
        {"method": "notifications/initialized"},
        {"id": 2, "method": "tools/list"},
        {
            "id": 3,
            "method": "tools/call",
            "params": {"name": "current_burn", "arguments": {"run_id": other}},
        },
        {"id": 4, "method": "tools/call", "params": {"name": "PRIVATE"}},
        *(
            {"id": index, "method": "tools/call", "params": {"name": name}}
            for index, name in enumerate(
                ("current_burn", "hotspots", "cache_health"), 5
            )
        ),
    ]
    wire = (
        b"x" * (MAX_REQUEST + 1)
        + b"\n"
        + b"".join(
            (json.dumps({"jsonrpc": "2.0", **request}) + "\n").encode()
            for request in requests
        )
    )
    output = io.BytesIO()
    serve(db, run, io.BytesIO(wire), output)
    assert b"PRIVATE" not in output.getvalue()
    lines = output.getvalue().splitlines(keepends=True)
    assert max(map(len, lines)) <= MAX_RESPONSE
    replies = list(map(json.loads, lines))
    assert len(replies) == 8
    assert all("error" in replies[index] for index in (0, 3, 4))
    tools = replies[2]["result"]["tools"]
    assert len(tools) == 3 and all(
        tool["annotations"]["readOnlyHint"] for tool in tools
    )
    burn, hotspots, cache = [
        json.loads(reply["result"]["content"][0]["text"]) for reply in replies[5:]
    ]
    assert burn["input"] == 9000 and len(hotspots) == 3 and cache["drops"] == 1
    with closing(connect(db, read_only=True)) as conn:
        assert (
            conn.execute("SELECT dirty_seq FROM read_model_meta").fetchone()[0] == seq
        )
