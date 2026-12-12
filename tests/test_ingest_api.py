import json
from contextlib import closing
from datetime import UTC, datetime

import httpx
import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from burndiff.analysis.quadratic import analyze_run, workflow_runs
from burndiff.cli import app
from burndiff.importers.base import Format
from burndiff.importers.watch import Watcher
from burndiff.ir.db import connect
from burndiff.ir.repo import Repository
from burndiff.ir.tokens import count_tokens
from burndiff.ir.watch_batch import MAX_INGEST_BYTES
from burndiff.proxy.capture import BoundedBytes, ResponseCapture
from burndiff.proxy.ingest import ingest
from burndiff.web.app import create_app

AUTH = {"Authorization": "Bearer ingest-test"}
PROMPT = (
    "<kandev-system>\nKandev Task ID: shared-task\nKandev Session ID: demo\n"
    "</kandev-system>\n[WORK — IMPLEMENT]\nTest task"
)


def _records(path, records):
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    return path


def _item(**payload):
    return {"type": "response_item", "payload": payload}


def _usage(response, tokens):
    return {
        "type": "token_usage_record",
        "response_id": response,
        "usage": {"in": tokens, "out": 5},
    }


def _cli(*args):
    result = CliRunner().invoke(app, list(map(str, args)))
    assert result.exit_code == 0, result.output


@pytest.mark.asyncio
async def test_ingest_auth_stream_limit_and_scrubbing(tmp_path, caplog):
    db = tmp_path / "ingest.db"
    secret = "sk-private-synthetic-value"
    batch = {
        "source": "codex",
        "source_key": secret,
        "label": secret,
        "run_meta": {"tags": {"stage": "work"}, "Authorization": secret},
        "session": {"source_session_id": secret, "meta": {"cookie": secret}},
        "turns": [
            {
                "turn_index": 0,
                "source_turn_id": secret,
                "provider": "openai",
                "model": "gpt-5.3-codex",
                "usage": {"input_tokens": 9},
                "meta": {"token": secret},
                "blocks": [
                    {
                        "kind": "tool_call",
                        "content": {"Authorization": f"Bearer {secret}"},
                        "target_path": f"/data/{secret}",
                        "args": {"x-api-key": secret},
                        "token_count": 3,
                    },
                ],
            }
        ],
    }
    encoded = json.dumps(batch).encode()
    app = create_app(db, ingest_token="ingest-test")
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://ingest.test"
        ) as client,
    ):
        for headers in (
            {},
            {"Authorization": "Bearer errado"},
            {"Authorization": "Basic ingest-test"},
        ):
            result = await client.post("/api/ingest", headers=headers, content=encoded)
            assert result.status_code == 401
            assert secret not in result.text
        bad_turn = dict(batch["turns"][0], turn_index=True)
        invalid = await client.post(
            "/api/ingest", headers=AUTH, json={**batch, "turns": [bad_turn]}
        )
        assert invalid.status_code == 422
        assert secret not in invalid.text
        unsafe = dict(batch["turns"][0], meta={"config_v1": {"client": secret, "project": "/private/path"}})
        invalid = await client.post(
            "/api/ingest", headers=AUTH, json={**batch, "turns": [unsafe]}
        )
        assert invalid.status_code == 422
        assert secret not in invalid.text and "/private/path" not in invalid.text

        async def chunks():
            yield encoded
            yield b" " * (MAX_INGEST_BYTES - len(encoded))
            yield b" "

        rejected = await client.post("/api/ingest", headers=AUTH, content=chunks())
        assert rejected.status_code == 413
        assert (await client.get("/api/runs")).json() == []
        accepted = await client.post(
            "/api/ingest",
            headers=AUTH,
            content=encoded.ljust(MAX_INGEST_BYTES, b" "),
        )
        assert accepted.status_code == 200
        assert accepted.json() == {
            "run_id": 1,
            "accepted_turns": 1,
            "max_turn_index": 0,
            "last_turn_blocks": 1,
        }
        dashboard = await client.get("/api/overview?hide_noise=false")
        assert dashboard.status_code == 200
        assert dashboard.json()["totals"]["input_tokens"] == 9
        assert dashboard.json()["facets"] == {
            "sources": ["codex"], "models": ["gpt-5.3-codex"],
        }
    with closing(connect(db, read_only=True)) as conn:
        assert secret not in "\n".join(conn.iterdump())
        [row] = conn.execute("SELECT blob_id, token_count, target_path FROM blocks")
        assert (
            Repository(conn).read_blob(row["blob_id"])
            == b'{"Authorization":"[REDACTED]"}'
        )
        assert (row["token_count"], row["target_path"]) == (3, "/data/[REDACTED]")
        assert json.loads(
            conn.execute("SELECT meta_json FROM sessions").fetchone()[0]
        ) == {
            "cookie": "[REDACTED]",
        }
    assert secret not in caplog.text


def test_exec_token_budget_matches_import_local_watch_and_ingest(tmp_path, monkeypatch):
    script = "await tools.exec_command({cmd: 'cat a.py'}); await tools.exec_command({cmd: 'cat b.py'});"
    output = "Both file reads returned their contents."
    path = _records(
        tmp_path / "exec.jsonl",
        [
            {"type": "session_meta", "payload": {"id": "exec-fixture"}},
            _item(type="custom_tool_call", name="exec", call_id="batch", input=script),
            _item(type="custom_tool_call_output", call_id="batch", output=output),
            _usage("resp_exec", 1000),
        ],
    )
    static, local, remote = (
        tmp_path / f"{name}.db" for name in ("static", "local", "remote")
    )
    args = ["watch", "--once", "--path", path, "--state", tmp_path / "cursor.json"]
    _cli("import", path, "--db", static)
    _cli(*args, "--db", local)

    with TestClient(create_app(remote, ingest_token="ingest-test")) as api:
        original_client = httpx.Client

        def post(request):
            assert request.headers["Authorization"] == AUTH["Authorization"]
            assert str(request.url) == "http://ingest.test/api/ingest"
            response = api.post(request.url.path, content=request.content, headers=AUTH)
            assert response.status_code == 200, response.text
            return httpx.Response(200, json=response.json())

        def client(**kwargs):
            assert kwargs["trust_env"] is False
            return original_client(transport=httpx.MockTransport(post), **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(httpx, "Client", client)
            patch.setenv("HTTP_PROXY", "http://proxy.invalid")
            _cli(*args, "--target", "http://ingest.test", "--token", "ingest-test")

    calls = count_tokens(script)
    results = count_tokens(output)
    expected = [
        ("tool_call", "a.py", (calls + 1) // 2),
        ("tool_call", "b.py", calls // 2),
        ("file_read", "a.py", (results + 1) // 2),
        ("file_read", "b.py", results // 2),
    ]
    for db in (static, local, remote):
        with closing(connect(db, read_only=True)) as conn:
            assert [
                tuple(row)
                for row in conn.execute(
                    "SELECT kind, target_path, token_count FROM blocks ORDER BY block_index"
                )
            ] == expected
            [run] = workflow_runs(conn)
            [session] = analyze_run(conn, run).sessions
            assert (
                sum(block.direct_tokens for block in session.blocks) == calls + results
            )
            assert (
                conn.execute(
                    "SELECT json_extract(meta_json, '$.provider_response_id') FROM turns"
                ).fetchone()[0]
                == "resp_exec"
            )


def _proxy_calls(db):
    for response, tokens in (("resp_1", 100), ("ctx-shared", 150)):
        body = BoundedBytes(4096)
        body.add(
            json.dumps(
                {
                    "model": "gpt-5.3-codex",
                    "input": [{"role": "user", "content": PROMPT}],
                }
            ).encode()
        )
        capture = ResponseCapture("openai_responses", "", False)
        capture.feed(
            json.dumps(
                {
                    "id": response,
                    "model": "gpt-5.3-codex",
                    "usage": {"input_tokens": tokens, "output_tokens": 5},
                }
            ).encode()
        )
        ingest(
            db,
            "openai_responses",
            None,
            datetime.now(UTC),
            {},
            200,
            body,
            "",
            capture,
            (),
            set(),
            None,
        )


@pytest.mark.parametrize("proxy_first", [False, True])
def test_watch_ingest_groups_proxy_codex_and_neon_in_both_delivery_orders(
    tmp_path, proxy_first
):
    db = tmp_path / "mixed.db"
    rollout = _records(
        tmp_path / "rollout.jsonl",
        [
            {"type": "session_meta", "payload": {"id": "rollout"}},
            {"type": "turn_context", "payload": {"turn_id": "ctx-shared"}},
            _item(type="message", role="user", content=PROMPT),
            _usage("resp_1", 101),
            _item(type="message", role="assistant", content="unique Codex response"),
            _usage("resp_2", 200),
            *(
                event
                for total, text in [(500, "legacy first"), (900, "legacy second")]
                for event in [
                    _item(type="message", role="assistant", content=text),
                    {
                        "type": "event_msg",
                        "payload": {
                            "type": "token_count",
                            "info": {
                                "total": total,
                                "last": {"in": total, "out": 5},
                            },
                        },
                    },
                ]
            ),
        ],
    )
    neon = _records(
        tmp_path / "neon.jsonl",
        [
            {"type": "USER_INPUT", "content": PROMPT},
            {
                "type": "PLANNER_RESPONSE",
                "id": "resp_1",
                "model": "gemini-4-neon-high",
                "input_tokens": 770,
                "output_tokens": 5,
                "content": "independent Neon response",
            },
        ],
    )

    with TestClient(create_app(db, ingest_token="ingest-test")) as client:

        def send(batch):
            result = client.post(
                "/api/ingest", headers=AUTH, content=batch.model_dump_json()
            )
            assert result.status_code == 200, result.text
            return result.json()

        watcher = Watcher(tmp_path / "cursor.json", "http-remote", send)
        if proxy_first:
            _proxy_calls(db)
        assert watcher.scan([rollout, neon], Format.AUTO) == 2
        if not proxy_first:
            _proxy_calls(db)

        [summary] = client.get("/api/runs").json()
        response = client.get(f"/api/runs/{summary['id']}/timeline")
        assert response.status_code == 200
        expected = [100, 150, 200, 500, 770, 900]
        assert (
            sorted(turn["input_tokens"] for turn in response.json()["turns"])
            == expected
        )

    with closing(connect(db, read_only=True)) as conn:
        [run] = workflow_runs(conn)
        assert run.sources == ("antigravity", "codex", "proxy")
        assert conn.execute("SELECT count(*) FROM turns").fetchone()[0] == 7
        burn = analyze_run(conn, run)
        assert len(burn.sessions) == 3
        assert (
            sorted(
                turn["input_tokens"]
                for session in burn.sessions
                for turn in session.turns
            )
            == expected
        )
        assert {
            block.preview for session in burn.sessions for block in session.blocks
        } >= {
            "unique Codex response",
            "legacy first",
            "legacy second",
            "independent Neon response",
        }


def test_live_batch_keeps_matching_static_fingerprint_private_and_ignores_equal_tail(tmp_path):
    db = tmp_path / "isolated.db"
    fingerprint = "0" * 64
    with closing(connect(db)) as conn:
        static = Repository(conn).upsert_run("codex", fingerprint, "Incomplete import")["id"]
    batch = {
        "source": "codex", "source_key": fingerprint, "label": "Live",
        "session": {"source_session_id": "session"},
        "turns": [{
            "turn_index": 0, "provider": "openai", "usage": {"input_tokens": 1},
            "blocks": [{"kind": "msg", "content": "first", "token_count": 1}],
        }],
    }
    with TestClient(create_app(db, ingest_token="ingest-test")) as client:
        response = client.post("/api/ingest", headers=AUTH, json=batch)
        assert response.status_code == 200
        live = response.json()["run_id"]
        assert live != static
        batch["turns"][0]["blocks"][0].update(content="replacement", token_count=2)
        replay = client.post("/api/ingest", headers=AUTH, json=batch)
        assert replay.status_code == 200
        assert replay.json() == {
            "run_id": live, "accepted_turns": 0, "max_turn_index": 0, "last_turn_blocks": 1,
        }
        assert [run["id"] for run in client.get("/api/runs").json()] == [live]
        [initial] = client.get(f"/api/runs/{live}/timeline").json()["turns"]

        with closing(connect(db, read_only=True)) as conn:
            assert tuple(conn.execute(
                "SELECT preview_200c, token_count FROM blocks"
            ).fetchone()) == ("first", 1)

        batch["turns"][0]["blocks"].append({
            "kind": "tool_result", "content": "late result", "token_count": 4,
        })
        grown = client.post("/api/ingest", headers=AUTH, json=batch)
        assert grown.status_code == 200
        assert grown.json() == {
            "run_id": live, "accepted_turns": 1, "max_turn_index": 0, "last_turn_blocks": 2,
        }
        [updated] = client.get(f"/api/runs/{live}/timeline").json()["turns"]
        assert updated["id"] == initial["id"]

    with closing(connect(db, read_only=True)) as conn:
        assert conn.execute("SELECT completed_at FROM runs WHERE id = ?", (static,)).fetchone()[0] is None
        assert [tuple(row) for row in conn.execute(
            "SELECT preview_200c, token_count FROM blocks ORDER BY block_index"
        )] == [("replacement", 2), ("late result", 4)]
