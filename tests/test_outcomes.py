import json
import time
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from burndiff.analysis.outcomes import report
from burndiff.cli import app
from burndiff.ir.db import connect
from burndiff.ir.outcomes import Snapshot
from burndiff.web.app import create_app
from burndiff.web.local import local_app

FIXTURE = Path(__file__).parent / "fixtures/outcomes.json"


def seed(conn):
    snapshot = Snapshot.read(FIXTURE)
    snapshot.save(conn)
    with conn:
        for task in snapshot.tasks:
            for attempt in task.attempts or [None]:
                session = attempt.session_id if attempt else task.task_id
                response = (
                    (attempt.response_ids or [session])[0] if attempt else session
                )
                tags = {"kandev_task_id": task.task_id, "kandev_session_id": session}
                run = conn.execute(
                    "INSERT INTO runs(source,source_key,label,completed_at,meta_json) VALUES ('codex',?,?,CURRENT_TIMESTAMP,?)",
                    (response, response, json.dumps(tags)),
                ).lastrowid
                sid = conn.execute(
                    "INSERT INTO sessions(run_id,source_session_id) VALUES (?,?)",
                    (run, session),
                ).lastrowid
                meta = {
                    "tags": tags,
                    "provider_response_id": response,
                    "reasoning_effort": "high",
                }
                conn.execute(
                    """INSERT INTO turns(session_id,turn_index,model,input_tokens,output_tokens,cached_read_tokens,cache_write_tokens,usage_source,cost_usd,meta_json)
                              VALUES (?,0,'observed',10,20,0,0,'provider',?,?)""",
                    (sid, 3 if response == "retry" else 1, json.dumps(meta)),
                )
    return snapshot


def test_execution_digests_and_verified_clock(tmp_path):
    with closing(connect(tmp_path / "history.db")) as conn:
        seed(conn)
        assert all(tree["release_seconds"] is None for tree in report(conn)["trees"])
        root = json.loads(FIXTURE.read_text())["tasks"][0]
        root.update(revision=3, verified_release_at="2026-01-01T11:00:00Z")
        attempt = root["attempts"][0]
        attempt.update(workflow_version="ship-1", fingerprints={"skills": "a" * 64})
        Snapshot.model_validate_json(json.dumps({"tasks": [root]})).save(conn)
        tree = next(item for item in report(conn)["trees"] if item["root_id"] == "root")
        assert tree["release_seconds"] == 3600 and tree["elapsed_seconds"] == 2700
        visit = tree["tasks"][0]["attempts"][0]
        assert visit["fingerprints"]["skills"] == "a" * 64
        assert visit["workflow_version"] == "ship-1"
        assert tree["tasks"][0]["attempts"][1]["fingerprints"] is None
        for invalid in ({"instructions": "raw"}, {"prompt": "a" * 64}):
            attempt["fingerprints"] = invalid
            with pytest.raises(ValueError, match="fingerprints"):
                Snapshot.model_validate_json(json.dumps({"tasks": [root]})).save(conn)
        assert "raw" not in Snapshot.load(conn).model_dump_json()


def test_scoped_snapshot_keeps_stamps_but_not_partial_tree_times(tmp_path):
    data = json.loads(FIXTURE.read_text())
    root = data["tasks"][0]
    root["verified_release_at"] = "2026-01-01T11:00:00Z"
    root["attempts"][0].update(
        workflow_version="ship-1", fingerprints={"tools": "b" * 64}
    )
    sidecar = tmp_path / "kandev.json"
    sidecar.write_text(json.dumps(data))
    with closing(connect(tmp_path / "scoped.db")) as conn:
        Snapshot.read(sidecar).matching({("first", "worker")}).save(conn)
        saved = Snapshot.load(conn)
        stored = next(task for task in saved.tasks if task.task_id == "root")
        assert stored.verified_release_at.isoformat() == "2026-01-01T11:00:00+00:00"
        assert stored.attempts[0].fingerprints.tools == "b" * 64
        assert stored.attempts[0].workflow_version == "ship-1"
        (tree,) = report(conn)["trees"]
        assert "missing_children" in tree["issues"]
        assert tree["release_seconds"] is None and tree["elapsed_seconds"] is None


def test_release_cohort_replay_and_prices(tmp_path):
    with closing(connect(tmp_path / "history.db")) as conn:
        snapshot = seed(conn)
        result = report(conn)
        (tree,) = [tree for tree in result["trees"] if tree["state"] == "delivered"]
        assert tree["known_usd"] == tree["calls"] == 7
        assert tree["returns"]["known_usd"] == 1 and not tree["issues"]
        assert tree["elapsed_seconds"] == 2700
        assert result["delivered"] == result["failed"] == 1
        assert result["per_delivery_usd"] == 10
        assert result["pending"]["known_usd"] == result["unknown"]["known_usd"] == 1
        assert tree["tasks"][1]["gitlab"][0]["state"] == "merged"
        snapshot.save(conn)
        Snapshot.model_validate({"tasks": [{"task_id": "root", "revision": 1}]}).save(
            conn
        )
        conn.execute("""INSERT INTO turns(session_id,turn_index,model,input_tokens,output_tokens,cached_read_tokens,cache_write_tokens,usage_source,cost_usd,meta_json)
                        SELECT session_id,1,model,10,20,0,0,'provider',1,meta_json FROM turns LIMIT 1""")
        assert report(conn) == result
        conn.execute("UPDATE turns SET cost_usd=NULL WHERE cost_usd=3")
        partial = report(conn)
        assert partial["closed"] == {"priced": 7, "calls": 8, "known_usd": 7}
        assert partial["per_delivery_usd"] is None
        conn.execute("DROP TABLE outcome_snapshots")
        legacy = report(conn)
        assert legacy["delivered"] == 0 and legacy["per_delivery_usd"] is None
        assert legacy["unknown"]["calls"] == 10


def test_shared_session_uses_execution_interval_not_current_step():
    with closing(connect(":memory:")) as conn:
        snapshot = seed(conn)
        task = next(item for item in snapshot.tasks if item.task_id == "first")
        task.revision += 1
        for attempt in task.attempts:
            attempt.response_ids = []
        snapshot.save(conn)
        conn.execute(
            "UPDATE turns SET timestamp='2026-01-01T10:20:00Z' WHERE json_extract(meta_json,'$.provider_response_id')='fix'"
        )
        result = report(conn)
        tree = next(item for item in result["trees"] if item["root_id"] == "root")
        assert tree["returns"]["known_usd"] == 1
        assert tree["calls"] == 7 and "missing_calls" in tree["issues"]
        assert result["per_delivery_usd"] is None


def test_invalid_ancestry_never_delivers():
    with closing(connect(":memory:")) as conn:
        Snapshot.model_validate(
            {
                "tasks": [
                    {
                        "task_id": key,
                        "parent_id": parent,
                        "revision": 1,
                        "verified_release_id": "wrong",
                    }
                    for key, parent in [("a", "b"), ("b", "a"), ("c", "absent")]
                ]
            }
        ).save(conn)
        result = report(conn)
        assert not result["delivered"] and result["unknown"]["roots"] == 2
        assert {"cycle", "missing_parent"} <= {
            issue for tree in result["trees"] for issue in tree["issues"]
        }


def transcript_with_markers(home):
    path = (
        home
        / ".gemini/antigravity-cli/brain/sample/.system_generated/logs/transcript.jsonl"
    )
    path.parent.mkdir(parents=True)
    records = [
        {
            "type": "USER_INPUT",
            "content": "<kandev-system>\nKandev Task ID: first\nKandev Session ID: worker\n</kandev-system>",
        },
        {
            "type": "PLANNER_RESPONSE",
            "model": "test",
            "timestamp": datetime.now(UTC).isoformat(),
            "input_tokens": 50,
            "output_tokens": 10,
        },
    ]
    path.write_text("".join(json.dumps(item) + "\n" for item in records))
    return path


@pytest.mark.parametrize("command", ["import", "watch"])
def test_automatic_history_is_scoped_and_refreshes_without_new_calls(
    tmp_path, monkeypatch, command
):
    monkeypatch.setenv("HOME", str(tmp_path))
    transcript = transcript_with_markers(tmp_path)
    sidecar = tmp_path / ".burndiff/local/kandev.json"
    sidecar.parent.mkdir(parents=True)
    entry = {
        "task": {"id": "first", "workflow_step_id": "current", "state": "done"},
        "revision": 1,
        "turns": [
            {
                "id": "turn-1",
                "session_id": "worker",
                "task_id": "first",
                "metadata": {
                    "workflow_step_id_at_start": "work",
                    "workflow_step_transition_id_at_start": 11,
                    "prompt": "SHOULD_NOT_PASS",
                },
            }
        ],
        "transitions": [
            {"id": str(number), "to_workflow_step_id": "work", "to_workflow_id": "past"}
            for number in (9, 11)
        ],
    }
    db = tmp_path / "history.db"
    options = (
        [str(transcript)]
        if command == "import"
        else ["--path", str(transcript), "--once", "--state", str(tmp_path / "cursor")]
    )
    for revision in (1, 2):
        entry.update(revision=revision, complete_history=revision == 2)
        sidecar.write_text(
            json.dumps(
                {
                    "history": [entry],
                    "tasks": [
                        {
                            "task_id": "unrelated",
                            "revision": 1,
                            "verified_release_id": "wrong",
                        }
                    ],
                }
            )
        )
        result = CliRunner().invoke(
            app, [command, "--db", str(db), "--kandev", *options]
        )
        assert result.exit_code == 0, (result.exception, result.output)
        with closing(connect(db, read_only=True)) as conn:
            data = report(conn)
            (tree,) = data["trees"]
            (visit,) = tree["tasks"][0]["attempts"]
            assert (
                visit["workflow_step_id"] == "work" and visit["workflow_id"] == "past"
            )
            assert visit["visit"] == (None if revision == 1 else 2)
            assert tree["calls"] == 1 and data["delivered"] == 0
            assert "partial_metadata" in tree["issues"]
            assert (
                "SHOULD_NOT_PASS"
                not in conn.execute("SELECT payload FROM outcome_snapshots").fetchone()[
                    0
                ]
            )


@pytest.mark.parametrize(
    "enabled,available,status",
    [(False, True, "off"), (True, False, "disconnected"), (True, True, "readable")],
)
def test_consent(tmp_path, monkeypatch, enabled, available, status):
    monkeypatch.setenv("HOME", str(tmp_path))
    transcript_with_markers(tmp_path)
    if available:
        (tmp_path / "kandev.json").write_bytes(FIXTURE.read_bytes())
    with TestClient(local_app(tmp_path, "testserver")) as client:
        response = client.post(
            "/local/consent",
            headers={"Origin": "http://testserver"},
            json={"kandev": enabled, "sources": ["antigravity"], "days": 1},
        )
        assert response.status_code == 200
        deadline = time.monotonic() + 5
        while client.get("/local/status").json()["phase"] != "ready":
            assert time.monotonic() < deadline
            time.sleep(0.02)
        result = client.get("/api/outcomes").json()
        assert client.get("/api/meta").json().get("has_outcomes", False) is (enabled and available)
        assert result["connection"] == {
            "sidecar": status,
            "producer": "unknown",
            "direct": False,
        }
        assert result["delivered"] == int(enabled and available)
        if enabled and available:
            (tree,) = result["trees"]
            assert [item["task_id"] for item in tree["tasks"]] == ["root", "first"]
            assert "missing_calls" in tree["issues"]
            panel = client.get("/api/outcomes/task?task_id=first").json()
            assert panel["root_id"] == "root" and panel["partial"]
            assert {node["task_id"] for node in panel["tasks"]} == {"first", "root"}
            assert "gitlab" not in json.dumps(panel)
            assert "finding_ids" not in json.dumps(panel)
            assert client.get("/api/outcomes/task?task_id=unrelated").status_code == 404


def test_remote_collector_and_offline_import(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    db = tmp_path / "remote.db"
    transcript = tmp_path / "rollout.jsonl"
    transcript.write_text(
        "\n".join(
            json.dumps(item)
            for item in [
                {"type": "session_meta", "payload": {"id": "plan-1"}},
                {
                    "type": "turn_context",
                    "payload": {"model": "observed", "effort": "high"},
                },
                {
                    "type": "token_usage_record",
                    "response_id": "resp_1",
                    "usage": {"in": 40, "out": 10},
                    "thread_tot": 50,
                },
            ]
        )
        + "\n"
    )
    runner = CliRunner()
    with TestClient(create_app(db, ingest_token="synthetic")) as client:
        endpoint = "/api/ingest/metadata"
        assert client.post(endpoint, content=FIXTURE.read_bytes()).status_code == 401
        assert (
            client.post(
                endpoint,
                headers={"Authorization": "Bearer synthetic"},
                json={"prompt": "private"},
            ).status_code
            == 422
        )

        def forward(request):
            return client.post(
                request.url.path, headers=request.headers, content=request.content
            )

        original = httpx.Client
        monkeypatch.setattr(
            httpx,
            "Client",
            lambda **kwargs: original(transport=httpx.MockTransport(forward), **kwargs),
        )
        for _ in range(2):
            result = runner.invoke(
                app,
                [
                    "watch",
                    "--path",
                    str(transcript),
                    "--source",
                    "codex",
                    "--once",
                    "--state",
                    str(tmp_path / "state"),
                    "--metadata",
                    str(FIXTURE),
                    "--target",
                    "https://collector.test",
                    "--token",
                    "synthetic",
                ],
            )
            assert result.exit_code == 0, (result.output, result.exception)
        result = client.get("/api/outcomes").json()
        assert result["closed"]["calls"] == 1 and result["delivered"] == 1
        root = next(tree for tree in result["trees"] if tree["root_id"] == "root")
        assert root["tasks"][0]["attempts"][0]["invocations"][0]["effort"] == "high"
        scoped = transcript_with_markers(tmp_path)
        sidecar = tmp_path / ".burndiff/local/kandev.json"
        sidecar.parent.mkdir(parents=True)
        sidecar.write_bytes(FIXTURE.read_bytes())
        sent = []

        def capture(request):
            if request.url.path == endpoint:
                sent.append(json.loads(request.content))
            return forward(request)

        monkeypatch.setattr(
            httpx,
            "Client",
            lambda **kwargs: original(transport=httpx.MockTransport(capture), **kwargs),
        )
        result = runner.invoke(
            app,
            [
                "watch",
                "--path",
                str(scoped),
                "--once",
                "--kandev",
                "--target",
                "https://collector.test",
                "--token",
                "synthetic",
            ],
        )
        assert result.exit_code == 0, (result.output, result.exception)
        (payload,) = sent
        assert {task["task_id"] for task in payload["tasks"]} == {"first", "root"}
        assert payload["gitlab"][0]["task_ids"] == ["first"]
    assert (
        runner.invoke(
            app, ["import", "--db", str(db), "--metadata", str(FIXTURE)]
        ).exit_code
        == 0
    )
