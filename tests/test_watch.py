import json
import time
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from burndiff.cli import app
from burndiff.importers import watch
from burndiff.importers.base import Format, JsonlRecords
from burndiff.ir.db import connect
from burndiff.ir.repo import Repository
from burndiff.web.app import create_app
from burndiff.web.local import local_app


def _record(kind, **fields):
    return json.dumps({"type": kind, **fields}).encode() + b"\n"


def _planner(**fields):
    return _record(
        "PLANNER_RESPONSE",
        model="gemini-4-neon-high",
        input_tokens=4000,
        output_tokens=10,
        **fields,
    )


def _snapshot(db):
    with closing(connect(db, read_only=True)) as conn:
        return {
            table: [
                tuple(row) for row in conn.execute(f"SELECT * FROM {table} ORDER BY id")
            ]
            for table in ("sessions", "turns", "blocks", "blobs")
        }


def test_watch_recovers_lost_response_and_updates_visible_tail(tmp_path, monkeypatch):
    file = tmp_path / "transcript.jsonl"
    result = _record("GENERIC", content="late file contents")
    file.write_bytes(
        _record("USER_INPUT", content="Read the fixture")
        + _planner(
            cache_read_tokens=3000,
            tool_calls=[{"name": "read_file", "args": {"Path": '"/data/a.py"'}}],
        )
        + result[:-2]
    )
    db = tmp_path / "watch.db"
    state = tmp_path / "cursor.json"
    target = watch.target_url("http://ingest.test")
    monkeypatch.setattr(watch, "sleep", lambda _: None)
    offsets = []
    lines = JsonlRecords.lines

    def track_lines(records):
        offsets.append(records.bytes_read)
        yield from lines(records)

    monkeypatch.setattr(JsonlRecords, "lines", track_lines)

    with TestClient(create_app(db, ingest_token="test-token")) as api:
        lose_response = False
        receipts = []

        def post(request):
            assert request.url == target
            response = api.post(
                request.url.path,
                content=request.content,
                headers={"Authorization": request.headers["Authorization"]},
            )
            assert response.status_code == 200
            receipts.append(response.json())
            if lose_response:
                raise httpx.ReadError("synthetic lost response after commit")
            return httpx.Response(200, json=response.json())

        with httpx.Client(
            transport=httpx.MockTransport(post),
            headers={"Authorization": "Bearer test-token"},
        ) as client:

            def watcher():
                return watch.Watcher(
                    state,
                    str(target),
                    lambda batch: watch.send_remote(client, target, batch),
                )

            running = watcher()
            assert running.scan([file], Format.AUTO) == 1
            assert receipts[-1] == {
                "run_id": 1,
                "accepted_turns": 1,
                "max_turn_index": 0,
                "last_turn_blocks": 2,
            }
            [summary] = api.get("/api/runs").json()
            assert summary["id"] == 1
            [initial] = api.get("/api/runs/1/timeline").json()["turns"]
            initial_state = state.read_bytes()
            complete_offset = file.stat().st_size - len(result[:-2])

            with file.open("ab") as stream:
                stream.write(result[-2:] + _planner(content="Second model call"))
            lose_response = True
            with pytest.raises(watch.WatchError, match="after three attempts"):
                running.scan([file], Format.AUTO)
            assert offsets[-1] == complete_offset
            assert state.read_bytes() == initial_state
            assert [ack["accepted_turns"] for ack in receipts] == [1, 2, 0, 0]
            committed = _snapshot(db)
            assert sum(1 for row in committed["blocks"] if row[3] == "file_read") == 1

            lose_response = False
            restarted = watcher()
            assert restarted.scan([file], Format.AUTO) == 1
            assert receipts[-1] == {
                "run_id": 1,
                "accepted_turns": 0,
                "max_turn_index": 1,
                "last_turn_blocks": 1,
            }
            assert _snapshot(db) == committed
            assert state.read_bytes() != initial_state
            assert restarted.scan([file], Format.AUTO) == 0

        turns = api.get("/api/runs/1/timeline").json()["turns"]
        assert [turn["turn_index"] for turn in turns] == [0, 1]
        assert turns[0]["id"] == initial["id"]
        assert turns[1]["cache_bust_confirmed"] == 1
        assert turns[1]["cache_bust_wasted_tokens"] == 3000
        with closing(connect(db, read_only=True)) as conn:
            [(live, completed)] = conn.execute(
                "SELECT json_extract(meta_json, '$.live'), completed_at FROM runs"
            )
            assert live == 1 and completed


def test_watch_prefers_full_and_follows_compact_sibling_in_same_conversation(tmp_path):
    conversation = "784bc5b4-bda6-4153-8d74-8a40322833fe"
    parent = tmp_path / "brain" / conversation / ".system_generated" / "logs"
    parent.mkdir(parents=True)
    compact = parent / "transcript.jsonl"
    full = parent / "transcript_full.jsonl"
    compact.write_bytes(
        _planner(content="abbreviated", session_id="explicit-on-compact")
    )
    full.write_bytes(_planner(content="complete full text"))

    with closing(connect(tmp_path / "watch.db")) as conn:
        watcher = watch.Watcher(
            tmp_path / "state.json", "local", Repository(conn).upsert_watch_batch
        )
        assert watcher.scan([compact], Format.AUTO) == 1
        with compact.open("ab") as stream:
            stream.write(_planner(content="compact is ahead"))
        assert watcher.scan([parent], Format.AUTO) == 1

        assert [
            tuple(row) for row in conn.execute("SELECT source_session_id FROM sessions")
        ] == [(conversation,)]
        assert [
            tuple(row)
            for row in conn.execute(
                "SELECT turn_index, preview_200c FROM turns JOIN blocks ON turn_id = turns.id ORDER BY turn_index"
            )
        ] == [(0, "complete full text"), (1, "compact is ahead")]
        assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1


@pytest.mark.parametrize("source, turns", [("codex", 2), ("claude", 2)])
def test_watch_cli_discovers_default_session_roots(
    tmp_path, monkeypatch, source, turns
):
    monkeypatch.setenv("HOME", str(tmp_path))
    root = tmp_path / (".codex/sessions" if source == "codex" else ".claude/projects")
    nested = root / "nested"
    nested.mkdir(parents=True)
    fixture = Path(__file__).parent / "fixtures" / f"{source}_sample.jsonl"
    (nested / "replay.jsonl").write_bytes(fixture.read_bytes())
    db = tmp_path / "watch.db"
    result = CliRunner().invoke(
        app, ["watch", "--source", source, "--once", "--db", str(db)]
    )
    assert result.exit_code == 0, result.output
    assert (tmp_path / ".burndiff" / "watch-state.json").is_file()
    with closing(connect(db, read_only=True)) as conn:
        assert conn.execute("SELECT count(*) FROM turns").fetchone()[0] == turns


def test_doctor_is_private_scoped_and_leaves_no_state(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    logs = tmp_path / ".gemini/antigravity-cli/brain/test/.system_generated/logs"
    logs.mkdir(parents=True)
    end = datetime.now(UTC)

    class FrozenClock:
        @staticmethod
        def now(tz):
            return end.astimezone(tz)

    monkeypatch.setattr("burndiff.doctor.datetime", FrozenClock)
    cutoff = end - timedelta(days=7)
    (logs / "transcript.jsonl").write_bytes(
        _planner(timestamp=(cutoff - timedelta(microseconds=1)).isoformat())
        + _planner(timestamp=cutoff.isoformat(), text="SECRET")
        + _record("PLANNER_RESPONSE", timestamp=end.isoformat(), model="unknown",
                  input_tokens=200, output_tokens=5, text="SECRET")
        + _planner(timestamp=(end + timedelta(microseconds=1)).isoformat())
        + _planner(text="SECRET")
    )
    runner = CliRunner()
    result = runner.invoke(app, ["doctor", "--source", "antigravity"])
    assert result.exit_code == 0, result.output
    assert "2 turns · 4215 tokens" in result.output
    assert "Pricing: 1/2" in result.output and "SECRET" not in result.output
    assert "missing costs are not zero" in result.output
    assert "Skipped 1" in result.output
    assert "No dated turns" in runner.invoke(app, ["doctor", "--source", "codex"]).output
    assert not (tmp_path / ".burndiff").exists()


def test_local_consent_and_restart(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    logs = tmp_path / ".gemini/antigravity-cli/brain/test/.system_generated/logs"
    logs.mkdir(parents=True)
    file = logs / "transcript.jsonl"
    now = datetime.now(UTC)
    file.write_bytes(_planner(timestamp=(now - timedelta(days=8)).isoformat())
                     + _planner(timestamp=now.isoformat()))
    root = tmp_path / "local"
    url = "/local/consent"
    body = {"sources": ["antigravity"], "days": 7}
    origin = {"Origin": "http://testserver"}
    opened = []
    original = Path.open

    def track(path, *args, **kwargs):
        if path == file:
            opened.append(path)
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", track)
    with TestClient(local_app(root, "testserver")) as client:
        assert client.get("/local/sources").json()["antigravity"] == 1
        assert client.post(url, json=body).status_code == 403
        assert client.post(url, json=body, headers={"Origin": "https://bad.test"}).status_code == 403
        assert client.get("/", headers={"Host": "bad.test"}).status_code == 403
        assert client.post(url, json={**body, "sources": []}, headers=origin).status_code == 422
    assert not opened and not (root / "consent.json").exists()
    for first in (True, False):
        with TestClient(local_app(root, "testserver")) as client:
            if first:
                assert client.post(url, json=body, headers=origin).status_code == 200
            assert client.post(url, json=body, headers=origin).status_code == 409
            deadline = time.monotonic() + 5
            while client.get("/local/status").json()["phase"] != "ready":
                assert time.monotonic() < deadline
                time.sleep(0.02)
        with closing(connect(root / "history.db", read_only=True)) as conn:
            assert [row[0] for row in conn.execute("SELECT timestamp FROM turns")] == [now.isoformat()]


def test_follow_codex_waits_for_provider_record_after_legacy_mirror(tmp_path):
    file = tmp_path / "rollout.jsonl"
    file.write_bytes(
        _record("session_meta", payload={"id": "session-demo"})
        + _record(
            "token_usage_record", response_id="resp_1",
            usage={"in": 40, "out": 10}, thread_tot=50,
        )
        + _record(
            "event_msg", payload={"type": "token_count", "info": {
                "total": 120, "last": {"in": 60, "out": 10},
            }},
        )
    )
    with closing(connect(tmp_path / "watch.db")) as conn:
        watcher = watch.Watcher(
            tmp_path / "state.json", "local", Repository(conn).upsert_watch_batch,
            follow=True,
        )
        assert watcher.scan([file], Format.CODEX) == 1
        assert conn.execute("SELECT count(*) FROM turns").fetchone()[0] == 1

        with file.open("ab") as stream:
            stream.write(_record(
                "token_usage_record", response_id="resp_2",
                usage={"in": 60, "out": 10, "cached": 11}, thread_tot=120,
            ))
        assert watcher.scan([file], Format.CODEX) == 1
        assert [tuple(row) for row in conn.execute(
            "SELECT turn_index, source_turn_id, cached_read_tokens FROM turns ORDER BY turn_index"
        )] == [(0, "resp_1", 0), (1, "resp_2", 11)]
