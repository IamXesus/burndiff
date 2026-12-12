import json
import zlib
from contextlib import asynccontextmanager, closing
from dataclasses import asdict

import httpx
import pytest
from typer.testing import CliRunner

from burndiff.analysis import quadratic
from burndiff.analysis.cache_diff import PreviousCall, analyze_cache
from burndiff.cli import app
from burndiff.demo import seed_demo
from burndiff.ir.db import connect
from burndiff.ir.models import Block, Session, Turn, Usage
from burndiff.ir.repo import Repository
from burndiff.web import app as web


@asynccontextmanager
async def web_client(db):
    app = web.create_app(db)
    async with (
        app.router.lifespan_context(app),
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://burndiff.test"
        ) as client,
    ):
        yield client


@pytest.mark.asyncio
async def test_cohorts_observed_snapshots_utc_coverage_and_legacy_gaps(tmp_path):
    from burndiff.importers.base import import_file

    db = tmp_path / "cohorts.db"
    path = tmp_path / "synthetic.jsonl"
    records = [
        {"type": "session_meta", "payload": {
            "id": "example", "cwd": "/private/work", "cli_version": "1.2.3",
            "git": {"repository_url": "https://sk-private@private/repo", "commit_hash": "a" * 40},
            "base_instructions": {"text": "private instructions"},
            "skills": [{"path": "/private/skill"}], "dynamic_tools": [{"name": "private"}],
        }},
        {"type": "turn_context", "payload": {"model": "gpt-4o", "effort": "high"}},
        {"type": "token_usage_record", "timestamp": "2026-03-02T00:01:00+02:00",
         "payload": {"usage": {"in": 100, "out": 20}}},
        {"type": "turn_context", "payload": {"model": "gpt-4o", "skills": ["private revision"]}},
        {"type": "token_usage_record", "timestamp": "2026-03-02T00:00:00Z",
         "payload": {"usage": {"in": 300, "out": 20}}},
    ]
    path.write_text("".join(json.dumps(record) + "\n" for record in records))
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = import_file(repo, path).run_id
        assert all("private" not in row[0] and len(row[0]) < 512
                   for row in conn.execute("SELECT meta_json FROM turns"))
        legacy = repo.upsert_run("claude", "old", "private")["id"]
        repo.write_turns(legacy, [
            Turn(Session(), 0, "anthropic", model="sk-private", usage=Usage(60)),
            Turn(Session(), 1, "anthropic", usage=Usage(999, source="truncated")),
        ])
        repo.complete_run(legacy, 0)
    async with web_client(db) as client:
        evidence = (await client.get(f"/api/runs/{run}/evidence")).json()
        first, second = [turn["snapshot"] for turn in evidence["turns"]]
        assert first["client"] == "1.2.3" and first["revision"] == "a" * 40
        assert first["project"].startswith("repo-")
        assert first["effort"] == "high" and second["effort"] is None
        assert first["instructions"] == second["instructions"]
        assert first["schemas"] == second["schemas"]
        assert first["skills"] != second["skills"] and first["config"] != second["config"]
        response = await client.get("/api/cohorts", params={
            "a_from": "2026-03-01", "a_to": "2026-03-01", "a_model": "gpt-4o",
            "a_project": first["project"], "a_config": first["config"],
        })
        assert "private" not in response.text and "private" not in json.dumps(evidence)
        result = response.json()
        left, right = result["a"], result["b"]
        assert left["tokens_per_session"] == 120 and left["sessions"] == 1
        assert left["excluded"] == {"filtered": 1, "missing": 2, "truncated": 0}
        assert left["usd_per_session"] == pytest.approx(0.00045)
        assert right["tokens_per_session"] == 250 and right["turns_per_session"] == 1.5
        assert right["priced"] == 2 and right["turns"] == 3 and right["sessions"] == 2
        assert right["known_usd"] == pytest.approx(0.0014) and right["usd_per_session"] is None
        assert right["excluded"]["truncated"] == 1 and right["missing_config"] == 1
        assert result["overlap"] == 1
        assert {"small", "overlap", "metadata", "pricing", "sources", "models"} <= set(result["warnings"])
        empty = (await client.get("/api/cohorts?b_config=absent")).json()["b"]
        assert empty["sessions"] == 0 and empty["tokens_per_session"] is None
        assert empty["known_usd"] is None and empty["excluded"]["missing"] == 2
        assert (await client.get("/api/cohorts?a_from=2026-02-02&a_to=2026-02-01")).status_code == 422


@pytest.mark.asyncio
async def test_context_import_gaps_unknown_sizes_and_compaction(tmp_path, monkeypatch):
    db = tmp_path / "context.db"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("codex", "profile", "private-label")["id"]
        repo.write_turns(
            run,
            [
                Turn(
                    Session(),
                    0,
                    "openai",
                    usage=Usage(2000, 0, 1400, 100),
                    blocks=[
                        Block("msg", "private-text", "system", token_count=12),
                        Block(
                            "file_read",
                            "private",
                            target_path="private/SKILL.md",
                            token_count=30,
                        ),
                        Block("msg", "private-unknown"),
                    ],
                ),
                Turn(
                    Session(),
                    2,
                    "openai",
                    usage=Usage(2100, 0, 100),
                    cache_bust_confirmed=True,
                    cache_bust_wasted_tokens=1400,
                    cache_bust_reason="private-reason",
                    cache_bust_diff="private-diff",
                    cache_bust_jsonpath="tools[0].private",
                    blocks=[Block("tool_result", "", token_count=0)],
                ),
                Turn(
                    Session(),
                    3,
                    "openai",
                    usage=Usage(source="truncated"),
                    is_compaction=True,
                    blocks=[Block("msg", "private-after", token_count=8)],
                ),
                Turn(
                    Session("another"), 0, "openai", usage=Usage(19, source="estimated")
                ),
            ],
        )
        repo.complete_run(run, 0)
        conn.execute(
            "UPDATE blocks SET token_count=NULL WHERE turn_id=1 AND block_index=2"
        )
        conn.commit()
    monkeypatch.setattr(
        Repository, "read_blob", lambda *_: pytest.fail("opened imported payload")
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=web.create_app(db)), base_url="http://local"
    ) as client:
        base = f"/api/runs/{run}/context?turn_id="
        response = await client.get(base + "2")
        assert "private" not in response.text and "preview" not in response.text
        data = response.json()
        assert (
            data["source"] == "reconstruction"
            and data["previous"]["input_tokens"] == 2000
        )
        assert data["cache"] == {
            "read": 100,
            "write": 0,
            "previous_read": 1400,
            "previous_write": 100,
            "confirmed": True,
            "lost": 1400,
            "reason": None,
            "section": "tools",
        }
        assert [
            (
                item["category"],
                item["first"],
                item["last"],
                item["direct_tokens"],
                item["repeat_tokens"],
                item["change"],
            )
            for item in data["blocks"]
        ] == [
            ("instructions", 1, 3, 12, 12, "retained"),
            ("skills", 1, 3, 30, 30, "retained"),
            ("messages", 1, 3, None, None, "retained"),
            ("results", 3, 3, 0, 0, "added"),
        ]
        compact = (await client.get(base + "3")).json()
        assert compact["compactions"][0]["id"] == 3
        assert compact["input_tokens"] is compact["cache"]["read"] is None
        assert [item["change"] for item in compact["blocks"]] == ["removed"] * 4 + [
            "added"
        ]
        separate = (await client.get(base + "4")).json()
        assert separate["previous"] is separate["cache"]["read"] is None
        assert separate["blocks"] == [] and separate["input_tokens"] == 19
        assert (await client.get(base + "99")).status_code == 404


@pytest.mark.asyncio
async def test_tools_scoped_sizes_outcomes_and_private_examples(tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    db = tmp_path / "tools.db"
    now = datetime.now(UTC)
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("codex", "profile", "private-label")["id"]
        blocks = [Block("msg", "private-message") for _ in range(6)]
        for size in [*range(1, 20), 200]:
            args = {"private-arg": size}
            blocks.extend(
                [
                    Block(
                        "tool_call",
                        args,
                        tool_name="read_file",
                        args=args,
                        is_error=size == 1,
                    ),
                    Block(
                        "file_read",
                        "private-result",
                        tool_name="read_file",
                        args=args,
                        token_count=size,
                        is_error=size == 1,
                    ),
                ]
            )
        blocks.extend(
            [
                Block("tool_call", "private-call", tool_name="read_file"),
                Block(
                    "tool_call", "private-call", tool_name="read_file", is_error=True
                ),
                Block("tool_call", "private-call", tool_name="private-name"),
                Block("tool_call", "private-call"),
            ]
        )
        repo.write_turns(
            run,
            [
                Turn(
                    Session(),
                    0,
                    "openai",
                    model="a",
                    timestamp=now.isoformat(),
                    usage=Usage(),
                    blocks=blocks,
                ),
                Turn(
                    Session(),
                    1,
                    "openai",
                    model="b",
                    timestamp=now.isoformat(),
                    usage=Usage(),
                    blocks=[Block("msg", "private-message")],
                ),
                Turn(
                    Session(),
                    2,
                    "openai",
                    model="a",
                    is_compaction=True,
                    usage=Usage(source="truncated"),
                    timestamp=(now - timedelta(days=2)).isoformat(),
                ),
                Turn(
                    Session("another"),
                    0,
                    "openai",
                    model="b",
                    usage=Usage(),
                    blocks=[
                        Block(
                            "tool_result",
                            "private-result",
                            tool_name="read_file",
                            is_error=True,
                        )
                    ],
                ),
            ],
        )
        repo.complete_run(run, 0)
        noise = repo.upsert_run("codex", "noise", "noise")["id"]
        repo.write_turns(
            noise,
            [
                Turn(
                    Session(),
                    0,
                    "openai",
                    usage=Usage(),
                    blocks=[Block("tool_call", "private", tool_name="Write")],
                )
            ],
        )
        repo.complete_run(noise, 0)
        conn.execute("UPDATE blocks SET token_count=NULL WHERE kind='tool_result'")
        conn.commit()
    monkeypatch.setattr(
        Repository, "read_blob", lambda *_: pytest.fail("opened import")
    )
    monkeypatch.setattr(
        "burndiff.web.api.analyze_run", lambda *_: pytest.fail("full trace")
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=web.create_app(db)), base_url="http://local"
    ) as client:
        response = await client.get("/api/tools")
        assert "private" not in response.text
        data = response.json()
        assert (data["turns"], data["incomplete_turns"]) == (4, 1)
        read, *rest = data["items"]
        assert {item["tool"] for item in rest} == {"other", "unknown"}
        assert read == {
            "tool": "read_file",
            "calls": 22,
            "matched_results": 20,
            "errors": 2,
            "known_outcomes": 21,
            "unmatched_results": 1,
            "sized_results": 20,
            "mean_tokens": 19.5,
            "p95_tokens": 19,
            "direct_tokens": 390,
            "context_results": 20,
            "context_tokens": 780,
            "examples": read["examples"],
        }
        assert len(read["examples"]) == 5
        example = read["examples"][0]
        assert example == {
            "run_id": run,
            "target": "op:1:7",
            "number": 1,
            "status": "matched",
            "is_error": True,
            "tokens": 1,
        }
        page = (
            await client.get(f"/api/runs/{run}/evidence?target=op:1:7&limit=1")
        ).json()
        assert page["operations"]["items"][0]["event"] == "file_read"
        filtered = (
            await client.get("/api/tools?model=a&source=codex&period=24h")
        ).json()
        assert filtered["turns"] == 1 and filtered["items"][0]["context_tokens"] == 390
        unmatched = (await client.get("/api/tools?model=b")).json()["items"][0]
        assert unmatched["unmatched_results"] == 1 and unmatched["known_outcomes"] == 0
        assert unmatched["direct_tokens"] is unmatched["p95_tokens"] is None
        assert (await client.get("/api/tools?source=proxy")).json()["items"] == []
        assert (await client.get("/api/tools?hide_noise=false")).json()["turns"] == 5
        assert (await client.get("/api/tools?period=bad")).status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "capture_response,early_result", [(True, False), (False, False), (True, True)]
)
async def test_tools_archive_history_copy_and_exact_replay(
    tmp_path, capture_response, early_result, monkeypatch
):
    from burndiff.analysis.prompt import prompt_blocks
    from burndiff.web import tools

    db = tmp_path / "tools.db"
    meta = {"kandev_task_id": "task-fixture"}
    args = {"cmd": "private-command"}
    call = {
        "type": "function_call",
        "name": "exec_command",
        "arguments": args,
        "call_id": "private-id",
    }
    result = {
        "type": "function_call_output",
        "call_id": "private-id",
        "output": "Process exited with code 1",
    }
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        proxy = repo.upsert_run("proxy", "proxy", "private", meta=meta)["id"]
        codex = repo.upsert_run("codex", "copy", "private", meta=meta)["id"]
        intro = {"role": "user", "content": "private-intro"}
        for index in range(4):
            history = [intro] if index == 0 else [intro, call, result]
            repo.write_turns(
                proxy,
                [
                    Turn(
                        Session(),
                        index,
                        "openai_responses",
                        model="canonical",
                        usage=Usage(),
                        source_turn_id=f"resp_{index}",
                        req_blob_id=repo.store_blob({"input": history}),
                        is_compaction=index == 3,
                        blocks=[Block("response", {"output": [call]})]
                        if index == 0 and capture_response
                        else [],
                    )
                ],
            )
        imported = [
            block
            for _, block in prompt_blocks("openai_responses", {"input": [call, result]})
        ]
        copies = [imported, []] if early_result else [[block] for block in imported]
        repo.write_turns(
            codex,
            [
                Turn(
                    Session(),
                    index,
                    "openai",
                    model="copy",
                    usage=Usage(),
                    meta={"provider_response_id": f"resp_{index}"},
                    blocks=copies[index],
                )
                for index in range(2)
            ],
        )
        repo.complete_run(codex, 0)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=web.create_app(db)), base_url="http://local"
    ) as client:
        response = await client.get("/api/tools")
        assert "private" not in response.text
        data = response.json()
        assert data["turns"] == 4
        (item,) = data["items"]
        assert (
            item["calls"]
            == item["errors"]
            == item["matched_results"]
            == item["known_outcomes"]
            == 1
        )
        assert item["unmatched_results"] == 0
        assert item["context_tokens"] == 3 * item["direct_tokens"] > 0
        target = item["examples"][0]["target"]
        page = (
            await client.get(f"/api/runs/{proxy}/evidence?target={target}&limit=1")
        ).json()
        assert page["target"] == target == ("op:1:2" if early_result else "op:2:1")
        (operation,) = page["operations"]["items"]
        assert operation["tool"] == "exec_command" and operation["exit_code"] == 1
        assert "preview" not in operation
        paired = (await client.get("/api/tools?source=codex&model=canonical")).json()
        assert (
            paired["turns"] == 2
            and paired["items"][0]["context_tokens"] == item["direct_tokens"]
        )
        assert (await client.get("/api/tools?model=copy")).json()["turns"] == 0
        tools.refresh_tool_profiles(db)
        with closing(connect(db, read_only=True)) as reader:
            payload = reader.execute(
                "SELECT payload FROM tool_profiles WHERE run_id=?", (proxy,)
            ).fetchone()[0]
            assert b"private" not in zlib.decompress(payload)
        with monkeypatch.context() as patch:
            patch.setattr(tools, "_records", lambda *_: pytest.fail("reopened blocks"))
            tools.refresh_tool_profiles(db)
            assert (await client.get("/api/tools")).json() == data
            filtered = await client.get("/api/tools?source=codex&model=canonical")
            assert filtered.json() == paired
        context = await client.get(f"/api/runs/{codex}/context?turn_id=6")
        assert "private" not in context.text and "event_key" not in context.text
        snapshot = context.json()
        assert snapshot["id"] == 2 and snapshot["source"] == "archive"
        assert [
            (entry["target"], entry["change"], entry["last"])
            for entry in snapshot["blocks"]
        ] == [
            ("op:1:0", "retained", 3),
            ("op:2:0", "added", 3),
            ("op:2:1", "added", 3),
        ]
        output = snapshot["blocks"][-1]
        assert (
            output["repeat_tokens"] == output["direct_tokens"] > 0
            and not output["can_cap"]
        )
        initial = (await client.get(f"/api/runs/{proxy}/context?turn_id=1")).json()
        assert initial["blocks"] == [dict(snapshot["blocks"][0], change="added")]
        with closing(connect(db)) as writer, writer:
            writer.execute("UPDATE turns SET meta_json='{}' WHERE id=6")
        changed = (await client.get("/api/tools")).json()
        assert changed["turns"] == 5
        tools.refresh_tool_profiles(db)
        assert (await client.get("/api/tools")).json() == changed


def test_tool_profile_upgrade_rejects_concurrent_stale_publish(tmp_path, monkeypatch):
    from burndiff.web import tools

    db = tmp_path / "v2.db"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("codex", "profile", "test")["id"]
        repo.write_turns(run, [Turn(Session(), 0, "openai", usage=Usage(), blocks=[
            Block("tool_call", "text", tool_name="read_file")
        ])])
        repo.complete_run(run, 0)
        conn.executescript("""
            DROP TRIGGER tool_revision_insert;
            DROP TRIGGER tool_revision_update;
            DROP TABLE tool_profiles;
            PRAGMA user_version=2;
        """)
        before = tools.tool_profile(conn, None, None, "all", False)
        assert before["items"][0]["errors"] == 0

    project = tools._project

    def concurrent_write(reader, workflow):
        snapshot = project(reader, workflow)
        with closing(connect(db)) as writer, writer:
            writer.execute("UPDATE blocks SET is_error=1")
        return snapshot

    with closing(connect(db)) as conn:
        with monkeypatch.context() as patch:
            patch.setattr(tools, "_project", concurrent_write)
            tools.refresh_tool_profiles(db)
        assert conn.execute("SELECT count(payload) FROM tool_profiles").fetchone()[0] == 0
        current = tools.tool_profile(conn, None, None, "all", False)
        assert current["items"][0]["errors"] == 1
        tools.refresh_tool_profiles(db)
        assert conn.execute("SELECT count(payload) FROM tool_profiles").fetchone()[0] == 1
        assert tools.tool_profile(conn, None, None, "all", False) == current


@pytest.mark.asyncio
async def test_tools_reuses_only_unchanged_request_history(tmp_path, monkeypatch):
    db = tmp_path / "tools-cache.db"
    call = {"type": "function_call", "name": "read_file", "call_id": "one"}
    result = {"type": "function_call_output", "call_id": "one", "output": "data"}
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("proxy", "proxy", "example")["id"]
        requests = [
            repo.store_blob({"input": history}) for history in ([call], [call, result])
        ]
        for index, blob in enumerate(requests):
            turn = Turn(
                Session(), index, "openai_responses", usage=Usage(), req_blob_id=blob
            )
            repo.write_turns(run, [turn])

    reads = []
    read_blob = Repository.read_blob

    def observe(repo, blob):
        reads.append(blob)
        return read_blob(repo, blob)

    monkeypatch.setattr(Repository, "read_blob", observe)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=web.create_app(db)), base_url="http://local"
    ) as client:

        async def profile():
            response = (await client.get("/api/tools")).raise_for_status()
            (item,) = response.json()["items"]
            return item

        first = await profile()
        assert first["errors"] == 0 and first["matched_results"] == 1
        assert await profile() == first
        assert reads == requests
        with closing(connect(db)) as conn, conn:
            conn.execute("UPDATE turns SET req_blob_id=NULL WHERE turn_index=1")
            conn.execute("DELETE FROM blobs WHERE id=?", (requests[1],))
            replacement = Repository(conn).store_blob(
                {"input": [call, dict(result, is_error=True)]}
            )
            assert replacement == requests[1]
            conn.execute(
                "UPDATE turns SET req_blob_id=? WHERE turn_index=1", (replacement,)
            )
        updated = await profile()
        assert updated["calls"] == updated["errors"] == updated["known_outcomes"] == 1
        assert updated["examples"][0]["target"] == first["examples"][0]["target"]
        assert reads == requests * 2


@pytest.mark.asyncio
@pytest.mark.parametrize("finished", [False, True])
async def test_tools_distinguish_retries_with_identical_arguments(tmp_path, finished):
    db = tmp_path / "retries.db"

    def call(key):
        return {
            "type": "function_call",
            "name": "exec_command",
            "arguments": {"cmd": "echo same"},
            "call_id": key,
        }

    def result(key, status):
        return {
            "type": "function_call_output",
            "call_id": key,
            "output": f"Process exited with code {status}",
        }

    history = [{"role": "user", "content": "check"}]
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("proxy", "retries", "Retries")["id"]
        for index, key in enumerate(["private-one", "private-two", None]):
            repo.write_turns(
                run,
                [
                    Turn(
                        Session(),
                        index,
                        "openai_responses",
                        usage=Usage(),
                        source_turn_id=f"resp_{index}",
                        req_blob_id=repo.store_blob({"input": history}),
                        blocks=[Block("response", {"output": [call(key)]})]
                        if key
                        else [],
                    )
                ],
            )
            if not key or (index == 1 and not finished):
                break
            history.extend([call(key), result(key, 1 - index)])

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=web.create_app(db)), base_url="http://local"
    ) as client:
        response = await client.get("/api/tools")
        assert "private-" not in response.text and "echo same" not in response.text
        (item,) = response.json()["items"]
        assert (item["calls"], item["errors"]) == (2, 1)
        assert (
            item["known_outcomes"] == item["matched_results"] == (2 if finished else 1)
        )
        assert item["unmatched_results"] == 0
        expected = [
            ("op:2:1", "matched", True),
            ("op:3:1", "matched", False) if finished else ("op:2:2", "missing", False),
        ]
        assert [
            (example["target"], example["status"], example["is_error"])
            for example in item["examples"]
        ] == expected
        base = f"/api/runs/{run}"
        if finished:
            context = await client.get(base + "/context?turn_id=3")
            assert "private-" not in context.text and "echo same" not in context.text
            assert [
                entry["target"]
                for entry in context.json()["blocks"]
                if entry["category"] == "tool_call"
            ] == ["op:2:0", "op:3:0"]
        waterfall = await client.get(base + "/trace")
        assert "private-" not in waterfall.text
        turns = waterfall.json()["root"]["children"][0]["children"][0]["children"]
        assert [(op["id"], op["is_error"]) for op in turns[1]["children"]] == [
            ("op:2:0", True),
            ("op:2:1", True),
            ("op:2:2", False),
        ]
        for target, status, failed in expected:
            replay = await client.get(base + f"/evidence?limit=1&target={target}")
            assert "private-" not in replay.text
            page = replay.json()
            (operation,) = page["operations"]["items"]
            assert operation["id"] == page["target"] == target
            assert operation["is_error"] is failed
            assert operation["event"] == (
                "tool_call" if status == "missing" else "tool_result"
            )


@pytest.mark.asyncio
async def test_hide_noise_filters_background_and_single_turn_runs(tmp_path):
    db = tmp_path / "noise.db"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        for label, kind, count, model in (
            ("work", "tagged", 2, "gpt-5.2"),
            ("single", "tagged", 1, "gpt-5.2"),
            ("Qwen background", "background", 100, "qwen3"),
        ):
            run = repo.upsert_run("proxy", label, label, meta={"run_kind": kind})
            req = repo.store_blob({"messages": [{"role": "user", "content": label}]})
            repo.write_turns(
                run["id"],
                [
                    Turn(
                        Session(),
                        i,
                        "openai_chat",
                        model=model,
                        usage=Usage(100),
                        req_blob_id=req,
                    )
                    for i in range(count)
                ],
            )

    async with web_client(db) as client:
        for hide, expected in (
            (True, {"work": (2, False)}),
            (
                False,
                {
                    "work": (2, False),
                    "single": (1, True),
                    "Qwen background": (100, False),
                },
            ),
        ):
            params = {"hide_noise": str(hide).lower()}
            runs = (await client.get("/api/runs", params=params)).json()
            overview = (await client.get("/api/overview", params=params)).json()
            assert overview["totals"]["turns"] == sum(
                turns for turns, _ in expected.values()
            )
            for entries in (runs, overview["top_runs"]):
                assert {
                    r["label"]: (r["turns"], r["is_single_turn"]) for r in entries
                } == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("dynamic_metadata", [False, True])
async def test_overview_prefix_and_cache_match_full_replay(
    tmp_path, monkeypatch, dynamic_metadata
):
    db = tmp_path / "replay.db"
    pricing = tmp_path / "pricing.json"
    monkeypatch.setenv("BURNDIFF_PRICING_PATH", str(pricing))

    def set_price(rate):
        rates = {"input": rate, "cached_read": rate / 10, "output": rate}
        pricing.write_text(json.dumps({"models": {"gpt-5.2": rates}}))

    set_price(1)
    heredoc = "python - <<EOF\n" + "print('details')\n" * 500 + "EOF"
    code = (
        'tools.exec_command({cmd:"cat src/a.py"});'
        f"tools.exec_command({{cmd:{json.dumps(heredoc)}}});"
    )
    tool = {"type": "custom", "name": "exec"}
    image = {"type": "input_image", "image_url": "data:image/jpeg;base64,YQ=="}
    initial = [
        {"type": "additional_tools", "tools": [tool]},
        {"type": "reasoning", "summary": "Original plan"},
        {"role": "user", "content": ["Inspect the file", image]},
        {"type": "custom_tool_call", "name": "exec", "call_id": "batch", "input": code},
    ]
    result = {
        "type": "custom_tool_call_output",
        "call_id": "batch",
        "is_error": True,
        "output": [
            {"exit_code": 1, "output": "missing"},
            {"exit_code": 0, "output": "done"},
            image,
        ],
    }
    expanded = [*initial, result]
    edited = list(expanded)
    edited[1] = {"type": "reasoning", "summary": "Edited plan"}
    # Keep the byte prefix at the compaction turn to prove it is discarded.
    compacted = [*edited, {"role": "user", "content": "Resume after compaction"}]
    final = [*compacted, {"role": "user", "content": "Finish"}]
    history = [
        initial,
        expanded,
        expanded,
        edited,
        compacted,
        final,
        final,
        "Different shape",
    ]

    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run_id = repo.upsert_run("proxy", "replay", "Replay")["id"]
        for i, entries in enumerate(history):
            tools = (
                [tool]
                if i < 6
                else [
                    tool,
                    {
                        "type": "function",
                        "name": "unused",
                        "description": "Unused schema. " * 300,
                    },
                ]
            )
            request = {"input": entries, "instructions": "Investigate", "tools": tools}
            if dynamic_metadata:
                request.update(metadata={"turn": i}, extra=i // 2)
            repo.write_turns(
                run_id,
                [
                    Turn(
                        Session(),
                        i,
                        "openai_responses",
                        model="gpt-5.2",
                        usage=Usage(5000, 100),
                        is_compaction=i == 4,
                        req_blob_id=repo.store_blob(request),
                    )
                ],
            )

    parts = []
    prompt_blocks = quadratic.prompt_blocks

    def observe(provider, request, *, state):
        parts.append(
            (
                state.offset,
                len(request["input"]) if isinstance(request["input"], list) else None,
            )
        )
        return prompt_blocks(provider, request, state=state)

    monkeypatch.setattr(quadratic, "prompt_blocks", observe)

    def analyze():
        with closing(connect(db, read_only=True)) as conn:
            return quadratic.analyze_run(conn, quadratic.workflow_runs(conn)[0])

    async with web_client(db) as client:

        async def reports():
            return [
                (await client.get(path)).raise_for_status().json()
                for path in ("/api/overview", "/api/runs", f"/api/runs/{run_id}")
            ]

        cold = await reports()
        burn = analyze()
        assert parts == [
            (0, 4),
            (4, 1),
            (5, 0),
            (0, 5),
            (0, 6),
            (6, 1),
            (0, 7),
            (0, None),
        ]
        assert await reports() == cold
        assert len(parts) == len(history)

        calls = [b for b in burn.sessions[0].blocks if b.kind == "tool_call"]
        assert [
            (b.target_path, b.is_error, b.from_exec, b.replayed_event) for b in calls
        ] == [
            ("src/a.py", True, True, False),
            (None, False, True, False),
            ("src/a.py", True, True, True),
            (None, False, True, True),
        ]
        assert [(b.first_seen_turn, b.last_seen_turn) for b in calls] == [
            (0, 3)
        ] * 2 + [(4, 6)] * 2
        assert {"thinking", "image", "tool_schema"} <= {
            b.kind for b in burn.sessions[0].blocks
        }
        assert cold[2]["findings"]["schema_tax"]
        assert cold[0]["waste_summary"]["cost_usd"] > 0

        def replay_all(repo, db_identity, turns, boundaries):
            return quadratic._lifetimes(repo, turns, boundaries, use_prefix=False)

        with monkeypatch.context() as patch:
            patch.setattr(quadratic, "_cached_lifetimes", replay_all)
            assert json.dumps(asdict(analyze())) == json.dumps(asdict(burn))
            assert json.dumps(await reports()) == json.dumps(cold)

        parsed = len(parts)
        set_price(2)
        overview, [run], detail = await reports()
        assert len(parts) == parsed
        assert (
            overview["totals"]["cost_usd"]
            == run["cost_usd"]
            == detail["metrics"]["cost_usd"]
        )
        assert run["cost_usd"] == pytest.approx(cold[1][0]["cost_usd"] * 2)
        assert detail["flamegraph"]["quadratic_cost_usd"] == pytest.approx(
            cold[2]["flamegraph"]["quadratic_cost_usd"] * 2
        )
        assert overview["waste_summary"]["cost_usd"] == pytest.approx(
            cold[0]["waste_summary"]["cost_usd"] * 2
        )


@pytest.mark.asyncio
async def test_problems_link_to_safe_evidence_and_respect_filters(tmp_path):
    db = tmp_path / "evidence.db"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("codex", "synthetic", "Fixture")["id"]
        session = Session("local")
        repo.write_turns(
            run,
            [
                Turn(
                    session,
                    0,
                    "openai_responses",
                    model="first",
                    usage=Usage(100, 1),
                    blocks=[
                        Block("msg", "private-transcript", "developer", token_count=12),
                        Block(
                            "file_read",
                            "private-skill",
                            "tool",
                            "example/SKILL.md",
                            token_count=9,
                        ),
                        Block(
                            "tool_result",
                            "Process exited with code 7\nOutput:\nprivate-stdout",
                            "tool",
                            tool_name="exec_command",
                            is_error=True,
                            token_count=5,
                        ),
                    ],
                ),
                Turn(
                    session,
                    1,
                    "openai_responses",
                    model="second",
                    usage=Usage(110, 1),
                    cache_bust_confirmed=True,
                    cache_bust_reason="private-reason",
                    cache_bust_wasted_tokens=50,
                ),
                Turn(
                    session,
                    2,
                    "openai_responses",
                    model="second",
                    usage=Usage(20, 1),
                    is_compaction=True,
                    blocks=[
                        Block(
                            "tool_result",
                            "private-output",
                            "tool",
                            tool_name="private-name",
                            is_error=True,
                        )
                    ],
                ),
            ],
        )
        repo.complete_run(run, 0)
    async with web_client(db) as client:
        overview = (await client.get("/api/overview")).json()["problems"]
        trace = (await client.get(f"/api/runs/{run}/trace")).json()
        scoped = (await client.get("/api/overview?model=second")).json()
        filtered = scoped["problems"]
        metadata = (
            await client.get(
                f"/api/turns/{overview[0]['turn_id']}/detail?previews=false"
            )
        ).json()
        assert len(metadata["blocks"]) == 3
        assert "private-" not in json.dumps(metadata)
    assert [item["kind"] for item in overview] == ["command", "tool", "cache", "output"]
    command, unknown, cache, output = overview
    assert command["code"] == 7 and command["tool"] == "exec_command"
    assert unknown["code"] is None and unknown["tool"] is None
    assert cache["reason"] is None and cache["tokens"] == 50
    assert filtered == [unknown, cache]
    assert scoped["problem_groups"] == [
        {"events": 1, "runs": 1, "examples": [item]} for item in filtered
    ]
    assert trace["problems"][:-1] == overview
    command_output = trace["problems"][-1]
    assert command_output["kind"] == "output"
    for item in (output, command_output):
        assert item["reason"] == "high_share" and item["saved_tokens"] == 0
    assert "private-" not in json.dumps(trace["problems"])
    turns = trace["root"]["children"][0]["children"][0]["children"]
    instructions, skill, result = turns[0]["children"]
    assert output["target"] == skill["id"] and command_output["target"] == result["id"]
    assert command["target"] == result["id"] and result["is_error"]
    assert "preview" not in result and "preview" not in instructions
    assert instructions["category"] == "instructions" and skill["category"] == "skills"
    assert skill["direct_tokens"] == 9 and skill["last_seen_turn"] == 1
    assert (
        turns[2]["is_compaction"] and turns[2]["children"][0]["id"] == unknown["target"]
    )


@pytest.mark.asyncio
async def test_trace_proves_reads_only_within_live_context(tmp_path):
    db = tmp_path / "scenario.db"
    hidden = "x" * 220 + "[REDACTED]"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("codex", "what-if", "Synthetic")["id"]
        texts = ["first", "first", "changed", "changed", hidden, hidden, "part", "part"]
        turns = []
        for index, text in enumerate(texts):
            blocks = [Block("file_read", text, "tool", "example.txt", "read_file")]
            if text == "part":
                blocks.insert(0, Block("tool_call", "read", tool_name="read_file", token_count=3))
            turns.append(Turn(
                Session(), index, "openai_responses", model="unknown-fixture",
                usage=Usage(100, 5, 40, 10), is_compaction=index == 3, blocks=blocks,
            ))
        repo.write_turns(run, turns)
        repo.complete_run(run, 0)
    async with web_client(db) as client:
        trace = (await client.get(f"/api/runs/{run}/trace")).json()
    turns = trace["root"]["children"][0]["children"][0]["children"]
    ops = [turn["children"][-1] for turn in turns]
    assert [op["repeat_of"] for op in ops] == [None, ops[0]["id"], *([None] * 6)]
    (finding,) = trace["findings"]["file_reread"]
    assert finding["count"] == 8 and finding["exact_count"] == 1
    assert finding["reasons"] == {
        "exact_read": 1,
        "changed_content": 3,
        "after_compaction": 1,
        "same_path": 2,
    }
    assert finding["saved_tokens"] == ops[1]["direct_tokens"] * 2
    assert all("content_hash" not in op for op in ops)
    assert turns[0]["input_rates"] is None and turns[0]["cost_usd"] is None
    assert turns[0]["cached_read_tokens"] == 40 and turns[0]["cache_write_tokens"] == 10


@pytest.mark.asyncio
async def test_demo_api_reports_only_confirmed_cache_busts(tmp_path):
    db = tmp_path / "demo.db"
    with closing(connect(db)) as conn:
        ids = seed_demo(Repository(conn))

    async with web_client(db) as client:
        highlights = (await client.get("/api/overview")).json()["problems"]
        assert [item["kind"] for item in highlights] == [
            "command",
            "cache",
            "output",
            "read",
            "schema",
            "loop",
        ]
        assert highlights[0]["code"] == 1
        loop = highlights[-1]
        assert loop["reason"] == "duplicate_args"
        assert (loop["duplicate_count"], loop["streak_length"]) == (2, 3)
        assert (await client.get("/")).status_code == 200
        runs = (await client.get("/api/runs")).json()
        assert {run["version"]: run["id"] for run in runs} == ids
        baseline = (await client.get(f"/api/runs/{ids['v1']}")).json()
        candidate = (await client.get(f"/api/runs/{ids['v2']}")).json()

        turns = [
            turn
            for session in baseline["sessions"]
            for turn in (
                await client.get(f"/api/sessions/{session['id']}/timeline")
            ).json()["turns"]
        ]
        confirmed = [turn for turn in turns if turn["cache_bust_confirmed"] == 1]
        drift = next(
            turn
            for turn in turns
            if turn["cache_bust_reason"] == "prefix_drift_unconfirmed"
        )
        short = [
            turn
            for turn in turns
            if turn["input_tokens"] == 300 and turn["cached_read_tokens"] == 0
        ]
        assert len(short) == 2 and all(
            turn["cache_bust_confirmed"] == 0 for turn in short
        )
        assert drift["id"] == short[1]["id"]
        assert baseline["metrics"]["cache_busts_count"] == len(confirmed) == 10
        assert candidate["metrics"]["cache_busts_count"] == 0

        root = f"/api/turns/{confirmed[0]['id']}/cache-diff"
        diff = (await client.get(root)).json()
        assert diff["cache_bust_jsonpath"] == "$.tools"
        assert diff["cache_bust_diff"].startswith("--- previous\n+++ current\n")
        assert diff["cache_bust_wasted_tokens"] > 0
        assert diff["cache_bust_cost_usd"] > 0
        context_url = f"/api/runs/{ids['v1']}/context?turn_id="
        context = (await client.get(context_url + str(confirmed[0]["id"]))).json()
        assert context["cache"]["section"] == "tools"
        assert context["cache"]["lost"] == diff["cache_bust_wasted_tokens"]
        assert any(block["category"] == "tool_schema" for block in context["blocks"])
        drift_context = (await client.get(context_url + str(drift["id"]))).json()
        assert (
            not drift_context["cache"]["confirmed"]
            and drift_context["cache"]["lost"] is None
        )
        assert drift_context["cache"]["reason"] == "prefix_drift_unconfirmed"
        assert (
            await client.get(f"/api/runs/{ids['v2']}/context?turn_id={drift['id']}")
        ).status_code == 404

        missing = next(
            turn
            for turn in confirmed
            if turn["cache_bust_reason"] == "prefix_unavailable"
        )
        unavailable = (
            await client.get(f"/api/turns/{missing['id']}/cache-diff")
        ).json()
        assert unavailable["cache_bust_reason"] == "prefix_unavailable"
        assert unavailable["cache_bust_jsonpath"] is None
        assert unavailable["cache_bust_diff"] is None

        run_turns = (await client.get(f"/api/runs/{ids['v1']}/timeline")).json()[
            "turns"
        ]
        assert [turn["run_turn_number"] for turn in run_turns] == list(range(1, 17))
        assert [turn["stage"] for turn in run_turns] == ["plan"] * 6 + ["dev"] * 4 + [
            "review"
        ] * 6
        review_overlap = [
            turn
            for turn in run_turns
            if turn["stage"] == "review" and turn["turn_index"] == 1
        ]
        assert len({turn["id"] for turn in review_overlap}) == len(review_overlap) == 2
        assert len({turn["session_id"] for turn in review_overlap}) == 2
        assert len({turn["run_turn_number"] for turn in review_overlap}) == 2
        for turn, reason in zip(
            review_overlap,
            ("cached_content_changed", "prefix_drift_unconfirmed"),
            strict=True,
        ):
            drawer = (await client.get(f"/api/turns/{turn['id']}/cache-diff")).json()
            assert drawer["id"] == turn["id"]
            assert drawer["session_id"] == turn["session_id"]
            assert drawer["turn_index"] == turn["turn_index"]
            assert drawer["cache_bust_reason"] == reason
            assert drawer["latency_ms"] is None
        first = run_turns[0]
        assert [
            first[key]
            for key in (
                "cached_read_tokens",
                "cache_write_tokens",
                "uncached_tokens",
                "output_tokens",
            )
        ] == [0, 8000, 6000, 160]
        assert (
            sum(
                first[key]
                for key in (
                    "cached_read_tokens",
                    "cache_write_tokens",
                    "uncached_tokens",
                    "output_tokens",
                )
            )
            == 14_160
        )
        for detail in (baseline, candidate):
            budget = detail["budget_breakdown"]
            assert (
                sum(
                    budget[key]
                    for key in (
                        "cached_tokens",
                        "uncached_non_bust_tokens",
                        "output_tokens",
                        "bust_budget_tokens",
                    )
                )
                == detail["metrics"]["total_tokens"]
            )


@pytest.mark.asyncio
async def test_web_analysis_routes_reuse_run_stages_and_metrics(tmp_path):
    db = tmp_path / "demo.db"
    with closing(connect(db)) as conn:
        ids = seed_demo(Repository(conn))

    async with web_client(db) as client:
        url = f"/api/runs/{ids['v1']}"
        detail = (await client.get(url)).json()
        result = await client.get(
            f"{url}/flamegraph", params={"stage": "plan", "metric": "cost_usd"}
        )
        graph = result.json()
        plan = detail["flamegraph"]["children"]["plan"]
        assert graph["metric"] == "cost_usd"
        assert graph["root"]["name"] == "plan"
        assert graph["root"]["value"] == plan["quadratic_cost_usd"]
        assert (
            graph["root"]["children"]["file_read"]["value"]
            == (plan["children"]["file_read"]["quadratic_cost_usd"])
        )
        assert (
            await client.get(f"{url}/flamegraph", params={"stage": "missing"})
        ).status_code == 404
        assert (
            await client.get(f"{url}/flamegraph", params={"metric": "missing"})
        ).status_code == 422
        findings = (await client.get(f"{url}/findings")).json()
        assert findings == detail["findings"]
        assert all(findings.values())

        compare = await client.get(
            "/api/compare", params={"a": "v1", "b": "v2", "flow": "kandev-mvp"}
        )
        comparison = compare.json()
        assert comparison["a"] == detail["metrics"]
        assert comparison["flamegraphs"]["a"] == detail["flamegraph"]
        assert set(comparison["stages"]) == {"plan", "dev", "review"}
        assert comparison["delta"]["total_tokens"] < 0
        assert (
            await client.get("/api/compare", params={"a": "missing", "b": "v2"})
        ).status_code == 400
        assert (await client.get("/api/sessions/999/timeline")).status_code == 404
        assert (await client.get("/api/turns/999/cache-diff")).status_code == 404


@pytest.mark.asyncio
async def test_web_readers_see_committed_proxy_writes_only(tmp_path, monkeypatch):
    db = tmp_path / "empty.db"
    monkeypatch.setattr(web, "STATIC", tmp_path / "no-static")
    async with web_client(db) as client:
        with closing(connect(db)) as writer:
            assert (await client.get("/api/runs")).json() == []
            assert (await client.get("/api/runs/99")).status_code == 404
            assert (await client.post("/api/ingest")).status_code == 404
            assert "bundle is missing" in (await client.get("/")).text
            assert writer.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
            writer.execute("BEGIN IMMEDIATE")
            row = Repository(writer).upsert_run("proxy", "synthetic", "Live capture")
            assert (await client.get("/api/runs")).json() == []
            writer.commit()
            assert (await client.get("/api/runs")).json()[0]["id"] == row["id"]
            assert (await client.post("/api/runs")).status_code == 405


def test_cli_default_ui_headless_demo_and_explicit_bind(tmp_path, monkeypatch):
    db = tmp_path / "synthetic.db"
    calls = []

    def serve(path, host, port, *, open_browser, ingest_token):
        calls.append((path, host, port, open_browser, ingest_token))

    monkeypatch.setattr(web, "serve", serve)
    runner = CliRunner()
    env = {"BURNDIFF_DB_PATH": str(db)}
    result = runner.invoke(app, ["demo", "--no-ui"], env=env)
    assert result.exit_code == 0, result.output
    assert calls == []
    result = runner.invoke(app, ["demo"], env=env)
    assert result.exit_code == 0, result.output
    assert calls == [(db, "127.0.0.1", 8788, True, None)]
    result = runner.invoke(app, ["ui", "--no-open", "--port", "9876", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert calls[-1] == (db, "127.0.0.1", 9876, False, None)
    for args, env in (
        (["--ingest-token", "explicit"], {"BURNDIFF_INGEST_TOKEN": "from-env"}),
        ([], {"BURNDIFF_INGEST_TOKEN": "from-env"}),
    ):
        result = runner.invoke(
            app, ["ui", "--no-open", "--db", str(db), *args], env=env
        )
        assert result.exit_code == 0, result.output
        assert calls[-1] == (
            db,
            "127.0.0.1",
            8788,
            False,
            args[-1] if args else "from-env",
        )


@pytest.mark.asyncio
async def test_tagged_import_shards_and_retag_visible_everywhere(tmp_path):
    db = tmp_path / "import.db"
    runner = CliRunner()

    def cli(*args):
        result = runner.invoke(app, ["--db", str(db), *args], env={"COLUMNS": "160"})
        assert result.exit_code == 0, result.output
        return result.stdout

    def import_stage(name, version, stage, run):
        path = tmp_path / name
        path.write_text(
            json.dumps(
                {
                    "type": "PLANNER_RESPONSE",
                    "content": name,
                    "input_tokens": 10,
                    "output_tokens": 4,
                }
            )
            + "\n",
            encoding="utf-8",
        )
        cli(
            "import",
            str(path),
            "--flow",
            " sample ",
            "--ver",
            version,
            "--stage",
            stage,
            "--run",
            run,
        )
        return path

    review = import_stage("review.jsonl", "v1", "draft", "first")
    import_stage("plan.jsonl", "v1", "plan", "first")
    import_stage("dev.jsonl", "v2", "dev", "second")
    import_stage("bench.jsonl", "v1", "bench", "first")
    import_stage("audit.jsonl", "v1", "audit", "first")
    listing = cli("runs")
    assert all(value in listing for value in ("Flow", "Ver", "sample", "v1", "first"))

    async with web_client(db) as client:
        before = (await client.get("/api/runs/2/timeline")).json()
        assert [turn["stage"] for turn in before["turns"]] == [
            "plan",
            "audit",
            "bench",
            "draft",
        ]
        original = before["turns"][-1]
        assert "Updated run tags." in cli("import", str(review), "--stage", "review")
        burns = cli("report", "2")
        assert "review → msg → assistant" in burns and "draft" not in burns
        comparison = json.loads(
            cli("compare", "v1", "v2", "--flow", "sample", "--json")
        )
        assert comparison["a_run_ids"] == [1]
        assert comparison["a"]["turns"] == 4
        assert set(comparison["stages"]) == {"plan", "dev", "review", "audit", "bench"}
        after = (await client.get("/api/runs/2/timeline")).json()
        assert after["run_id"] == 1
        assert [turn["stage"] for turn in after["turns"]] == [
            "plan",
            "review",
            "audit",
            "bench",
        ]
        assert after["turns"][1] == dict(original, stage="review", run_turn_number=2)
        session = (
            await client.get(f"/api/sessions/{original['session_id']}/timeline")
        ).json()
        assert session["turns"] == [after["turns"][1]]


@pytest.mark.asyncio
async def test_neon_budget_caps_loss_but_keeps_original_diagnosis(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("BURNDIFF_PRICING_PATH", str(tmp_path / "missing.toml"))
    db = tmp_path / "budget.db"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("antigravity", "budget", "Neon")["id"]
        turn = Turn(
            Session(),
            0,
            "antigravity",
            model="gemini-4-neon-xhigh",
            usage=Usage(37_410, 1540),
        )
        analyze_cache(
            turn, PreviousCall(Usage(508_145, cache_write_tokens=508_145), None)
        )
        repo.write_turns(run, [turn])
        repo.complete_run(run, 0)

    async with web_client(db) as client:
        detail = (await client.get(f"/api/runs/{run}")).json()
        [turn] = (await client.get(f"/api/runs/{run}/timeline")).json()["turns"]
        drawer = (await client.get(f"/api/turns/{turn['id']}/cache-diff")).json()
        assert detail["metrics"]["total_tokens"] == 38_950
        assert detail["budget_breakdown"] == {
            "cached_tokens": 0,
            "uncached_non_bust_tokens": 0,
            "output_tokens": 1540,
            "bust_budget_tokens": 37_410,
            "bust_budget_cost_usd": pytest.approx(0.067338),
        }
        assert turn["bust_budget_tokens"] == 37_410
        assert (
            drawer["cache_bust_wasted_tokens"]
            == detail["metrics"]["cache_bust_wasted_tokens"]
            == 508_145
        )
        assert (
            drawer["cache_bust_cost_usd"]
            == detail["metrics"]["cache_bust_cost_usd"]
            == pytest.approx(0.914661)
        )


@pytest.mark.asyncio
async def test_run_cost_and_waste_keep_the_priced_share_of_mixed_turns(
    tmp_path, monkeypatch
):
    db = tmp_path / "partial.db"
    monkeypatch.setenv("BURNDIFF_PRICING_PATH", str(tmp_path / "absent"))
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run_id = repo.upsert_run("codex", "mixed", "mixed")["id"]
        repo.write_turns(
            run_id,
            [
                Turn(
                    Session(),
                    i,
                    "openai",
                    model="gpt-6.2-sol" if i < 60 else "gpt-5.6-luna",
                    usage=Usage(2000, 100),
                    blocks=[Block("tool_result", "fixture", token_count=2000)]
                    if i == 0
                    else [],
                )
                for i in range(61)
            ],
        )
        repo.complete_run(run_id, 0)
    async with web_client(db) as client:
        result = await client.get(f"/api/runs/{run_id}")
        assert result.status_code == 200
        detail = result.json()
        [listed] = (await client.get("/api/runs")).json()
        overview = (await client.get("/api/overview")).json()
    assert (
        listed["cost_usd"]
        == overview["totals"]["cost_usd"]
        == detail["metrics"]["cost_usd"]
    )
    assert listed["cost_partial"] is overview["totals"]["cost_partial"] is True
    assert overview["waste_summary"] == detail["waste_summary"]
    for metrics in (detail["metrics"], detail["stages"]["default"]):
        assert metrics["turns"] == 61
        assert metrics["cost_usd"] == pytest.approx(60 * 0.0049)
        assert metrics["unpriced_turns"] == 1
        assert metrics["cost_partial"] is True
    assert detail["waste_summary"] == {
        "tokens": 61 * 1500,
        "cost_usd": pytest.approx(60 * 0.0035 * (1500 / 2000)),
        "unpriced_turns": 1,
        "cost_partial": True,
    }


@pytest.mark.asyncio
async def test_legacy_null_costs_and_zero_live_repricing_across_reports(
    tmp_path, monkeypatch
):
    db = tmp_path / "legacy.db"
    pricing = tmp_path / "pricing.toml"
    monkeypatch.setenv("BURNDIFF_PRICING_PATH", str(pricing))
    monkeypatch.setattr("burndiff.analysis.quadratic.count_tokens", len)
    monkeypatch.setattr("burndiff.ir.repo.count_tokens", len)
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        for label, model, usage, lost, blocks in (
            (
                "Legacy",
                "synthetic-unknown",
                Usage(1000, 100, 200, 300),
                1900,
                [
                    Block("file_read", "a" * 1000, target_path="data/example.txt"),
                    Block("file_read", "a" * 1000, target_path="data/example.txt"),
                    Block("msg", "s" * 100, role="system"),
                    Block("msg", "u" * 100, role="user"),
                ],
            ),
            ("Known zero", "gpt-5.2", Usage(), 0, [Block("msg", "zero")]),
        ):
            run = repo.upsert_run("claude", label, label)["id"]
            repo.write_turns(
                run,
                [
                    Turn(
                        Session(),
                        0,
                        "anthropic",
                        model=model,
                        usage=usage,
                        blocks=blocks,
                        meta={
                            "cache_write_1h_tokens": 100 if lost else 0,
                            "latency_ms": 42,
                        },
                        cache_bust_confirmed=True,
                        cache_bust_reason="prefix_unavailable",
                        cache_bust_wasted_tokens=lost,
                    )
                ],
            )
            repo.complete_run(run, 0)

    def report(run_id):
        result = CliRunner().invoke(
            app, ["--db", str(db), "report", str(run_id)], env={"COLUMNS": "220"}
        )
        assert result.exit_code == 0, result.output
        return result.stdout

    async def verify(client, run_id, cost, bust, file_cost=None):
        detail = (await client.get(f"/api/runs/{run_id}")).json()
        [turn] = (await client.get(f"/api/runs/{run_id}/timeline")).json()["turns"]
        [session_turn] = (
            await client.get(f"/api/sessions/{turn['session_id']}/timeline")
        ).json()["turns"]
        drawer = (await client.get(f"/api/turns/{turn['id']}/cache-diff")).json()
        [listed] = (
            await client.get("/api/runs", params={"model": turn["model"]})
        ).json()
        dashboard = (
            await client.get(
                "/api/overview",
                params={
                    "model": turn["model"],
                    "hide_noise": False,
                },
            )
        ).json()
        comparison_costs = (
            await client.get("/api/compare", params={"a": run_id, "b": run_id})
        ).json()
        assert (
            listed["cost_usd"]
            == dashboard["totals"]["cost_usd"]
            == comparison_costs["a"]["cost_usd"]
            == cost
        )
        assert (
            listed["cache_bust_cost_usd"]
            == dashboard["totals"]["cache_bust_cost_usd"]
            == bust
        )
        assert dashboard["waste_summary"] == detail["waste_summary"]
        assert turn == session_turn
        assert turn["latency_ms"] == drawer["latency_ms"] == 42
        for surface in (detail["metrics"], turn, drawer):
            assert surface["cost_usd"] == cost
            assert surface["cache_bust_cost_usd"] == bust
        assert detail["metrics"]["unpriced_turns"] == int(cost is None)
        assert detail["metrics"]["cost_partial"] is False
        if run_id == 1:
            assert (turn["uncached_tokens"], turn["bust_budget_tokens"]) == (500, 800)
            assert detail["budget_breakdown"]["bust_budget_cost_usd"] == (
                None if cost is None else pytest.approx(0.0024)
            )
            assert [entry["category"] for entry in detail["culprits"]] == [
                "file_read",
                "file_read",
                "msg",
                "system",
            ]
            assert detail["culprits"][1]["tags"] == [
                "tool_output_explosion",
                "file_reread",
            ]
            expected_file_cost = None if file_cost is None else pytest.approx(file_cost)
            assert detail["culprits"][0]["quadratic_cost_usd"] == expected_file_cost
            findings = (await client.get("/api/runs/1/findings")).json()
            assert findings == detail["findings"]
            explosion = findings["tool_output_explosion"][0]
            reread = findings["file_reread"][0]
            assert (
                explosion["direct_tokens"],
                explosion["turns"],
                explosion["first_seen_turn"],
                explosion["last_seen_turn"],
            ) == (1000, 1, 0, 0)
            assert explosion["saved_tokens"] == 500
            assert reread["saved_tokens"] == 1000
            assert explosion["saved_cost_usd"] == (
                None if file_cost is None else pytest.approx(file_cost / 2)
            )
            assert reread["saved_cost_usd"] == expected_file_cost
            assert detail["waste_summary"] == {
                "tokens": 1500,
                "cost_usd": None
                if file_cost is None
                else pytest.approx(file_cost * 1.5),
                "unpriced_turns": int(file_cost is None),
                "cost_partial": False,
            }
            comparison = (
                await client.get("/api/compare", params={"a": 1, "b": 2})
            ).json()
            driver = comparison["top_drivers"][0]
            assert driver["path"] == ["default", "file_read", "data/example.txt"]
            assert driver["quadratic_tokens"] == -2000
            assert driver["quadratic_cost_usd"] == (
                None if file_cost is None else pytest.approx(-2 * file_cost)
            )
        else:
            assert detail["culprits"][0]["quadratic_cost_usd"] == 0.0
            assert detail["budget_breakdown"]["bust_budget_cost_usd"] == 0.0

    async with web_client(db) as client:
        await verify(client, 1, None, None)
        await verify(client, 2, 0.0, 0.0)
        unknown = report(1)
        assert "2,200 quadratic · —" in unknown
        assert "префикс недоступен" in unknown and "$0.00" not in unknown
        assert "quadratic · $0.00" in report(2)
        pricing.write_text(
            """
            [models."synthetic-unknown"]
            input = 4
            cached_read = 1
            cache_write_5m = 6
            cache_write_1h = 8
            output = 10
            """,
            encoding="utf-8",
        )
        await verify(
            client,
            1,
            pytest.approx(0.0052),
            pytest.approx(0.0057),
            0.0042 * 1000 / 2200,
        )
        live = report(1)
        assert "2,200 quadratic · $0.0042" in live
        assert "$0.0057" in live and "$0.000955" in live
        pricing.write_text("[models.", encoding="utf-8")
        await verify(client, 1, None, None)
        await verify(client, 2, 0.0, 0.0)

    with closing(connect(db, read_only=True)) as conn:
        assert [
            tuple(row)
            for row in conn.execute("SELECT cost_usd, cache_bust_cost_usd FROM turns")
        ] == [(None, None), (None, None)]


@pytest.mark.asyncio
async def test_overview_waste_deduplicates_intersecting_findings_on_selected_turns(
    tmp_path, monkeypatch
):
    from burndiff.analysis.quadratic import analyze_run, workflow_runs
    from burndiff.web.api import _findings

    db = tmp_path / "findings.db"
    monkeypatch.setenv("BURNDIFF_PRICING_PATH", str(tmp_path / "absent"))
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run_id = repo.upsert_run("codex", "one", "Harness")["id"]
        repo.write_turns(
            run_id,
            [
                Turn(
                    Session(),
                    0,
                    "openai",
                    model="gpt-5.2",
                    usage=Usage(2500, 10),
                    blocks=[
                        Block(
                            "file_read",
                            "first",
                            target_path="fixtures/data.txt",
                            token_count=2000,
                        ),
                        Block(
                            "file_read",
                            "first",
                            target_path="fixtures/data.txt",
                            token_count=2000,
                        ),
                    ],
                ),
                Turn(
                    Session(),
                    1,
                    "openai",
                    model="gpt-4.1",
                    usage=Usage(2500, 10),
                    is_compaction=True,
                    blocks=[
                        Block(
                            "msg", "same usage as file read", "user", token_count=2000
                        )
                    ],
                ),
                Turn(Session(), 2, "openai", model="gpt-5.2", usage=Usage(2500, 10)),
            ],
        )
        repo.complete_run(run_id, 0)
        [run] = workflow_runs(conn)
        findings, _, exact = _findings(analyze_run(conn, run))
        file_ids = {
            row["id"]
            for row in conn.execute("SELECT id FROM turns WHERE model = 'gpt-5.2'")
        }
        _, _, selected = _findings(analyze_run(conn, run, turn_ids=file_ids))

    assert len(findings["tool_output_explosion"]) == 2
    assert findings["file_reread"][0]["saved_tokens"] == 2000
    assert exact["tokens"] == 3500  # 1500 for the first read and 2000 for the second
    async with web_client(db) as client:
        overview = (await client.get("/api/overview")).json()
        assert overview["waste_summary"] == exact
        assert overview["totals"]["total_tokens"] == 7530
        filtered = (
            await client.get("/api/overview", params={"model": "gpt-5.2"})
        ).json()
        assert filtered["totals"]["total_tokens"] == 5020
        assert filtered["waste_summary"] == selected == exact
        messages = (
            await client.get("/api/overview", params={"model": "gpt-4.1"})
        ).json()
        assert messages["totals"]["total_tokens"] == 2510
        assert messages["waste_summary"] == {
            "tokens": 0,
            "cost_usd": 0,
            "unpriced_turns": 0,
            "cost_partial": False,
        }


@pytest.mark.asyncio
async def test_dashboard_and_trace_count_confirmed_pairs_once_and_keep_legacy_context(
    tmp_path, monkeypatch
):
    from datetime import UTC, datetime, timedelta

    db = tmp_path / "trace.db"
    pricing = tmp_path / "pricing.json"
    monkeypatch.setenv("BURNDIFF_PRICING_PATH", str(pricing))
    metadata = {"kandev_task_id": "task-fixture"}
    now = datetime.now(UTC)
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        proxy = repo.upsert_run(
            "proxy", "kandev:task-fixture", "Cache audit", meta=metadata
        )["id"]
        codex = repo.upsert_run("codex", "transcript", "Transcript", meta=metadata)[
            "id"
        ]
        for index, key in enumerate(("resp_1", "ctx_1")):
            repo.write_turns(
                proxy,
                [
                    Turn(
                        Session(),
                        index,
                        "openai_responses",
                        source_turn_id=key,
                        model="gpt-5.2",
                        timestamp=(
                            now - timedelta(minutes=100 - index * 60)
                        ).isoformat(),
                        req_blob_id=repo.store_blob(
                            {"input": [{"role": "user", "content": "Inspect data"}]}
                        ),
                        meta={"latency_ms": 400, "tags": {"stage": "dev"}},
                        usage=Usage(2500, 10, 2000),
                        cache_bust_confirmed=index == 0,
                        cache_bust_wasted_tokens=500 if index == 0 else None,
                        cache_bust_jsonpath="tools[0]" if index == 0 else None,
                        cache_bust_diff="--- previous\n+++ current\n-old\n+new"
                        if index == 0
                        else None,
                    ),
                ],
            )
        repo.write_turns(
            codex,
            [
                Turn(
                    Session(),
                    0,
                    "openai",
                    source_turn_id="resp_1",
                    model="gpt-5.2",
                    timestamp=now.isoformat(),
                    usage=Usage(2501, 10),
                    meta={"provider_response_id": "resp_1", "turn_id": "ctx_1",
                          "config_v1": {"client": "1.2.3", "project": "repo-" + "b" * 24}},
                    blocks=[
                        Block(
                            "tool_call",
                            {"api_key": "test-secret", "query": "ф" * 17000},
                            tool_name="kandev:list_tasks",
                            is_error=True,
                        )
                    ],
                ),
                Turn(
                    Session(),
                    1,
                    "openai",
                    source_turn_id="ctx_1",
                    model="unpriced-fixture",
                    timestamp=(now - timedelta(days=8)).isoformat(),
                    usage=Usage(2500, 10),
                    meta={"turn_id": "ctx_1", "tags": {"stage": "review"}},
                    blocks=[
                        Block(
                            "file_read",
                            "legacy output",
                            target_path="src/main.py",
                            token_count=42,
                        )
                    ],
                    is_compaction=True,
                ),
                Turn(
                    Session(),
                    2,
                    "openai",
                    source_turn_id="resp_2",
                    model="gpt-5.2",
                    timestamp=now.isoformat(),
                    usage=Usage(2500, 10),
                    blocks=[Block("thinking", "unmatched reasoning", token_count=15)],
                ),
            ],
        )
        repo.complete_run(codex, 0)
        duplicate_id = conn.execute(
            "SELECT id FROM turns WHERE source_turn_id='resp_1' AND req_blob_id IS NULL"
        ).fetchone()[0]

    async with web_client(db) as client:
        cohorts = (await client.get("/api/cohorts", params={
            "a_source": "codex", "a_project": "repo-" + "b" * 24, "b_source": "proxy",
        })).json()
        assert cohorts["copies"] == 1 and cohorts["overlap"] == 1
        assert cohorts["a"]["turns"] == 1 and cohorts["a"]["tokens_per_session"] == 2510
        assert cohorts["b"]["turns"] == 2 and cohorts["b"]["tokens_per_session"] == 5020
        for prices in (
            {"input": 1, "cached_read": 0.1, "output": 1},
            {"input": 0, "cached_read": 0, "output": 0},
        ):
            pricing.write_text(json.dumps({"models": {"gpt-5.2": prices}}))
            [entry] = (
                await client.get(
                    "/api/runs", params={"q": "TASK-FIXTURE", "hide_noise": True}
                )
            ).json()
            overview = (await client.get("/api/overview")).json()
            detail = (await client.get(f"/api/runs/{codex}")).json()
            compare = (
                await client.get("/api/compare", params={"a": codex, "b": proxy})
            ).json()
            profile = (await client.get(f"/api/runs/{proxy}/trace")).json()
            trace = profile["root"]
            for surface in (
                entry,
                overview["totals"],
                detail["metrics"],
                compare["a"],
                compare["b"],
            ):
                assert surface["total_tokens"] == 4 * 2510
                assert surface["turns"] == 4
                assert surface["unpriced_turns"] == 1
                assert surface["cost_partial"] is True
                assert surface["cost_usd"] == pytest.approx(
                    (
                        3500 * prices["input"]
                        + 4000 * prices["cached_read"]
                        + 30 * prices["output"]
                    )
                    / 1e6
                )
            assert trace["total_tokens"] == entry["total_tokens"]
            assert trace["cost_usd"] == entry["cost_usd"]
            assert entry["sources"] == ["codex", "proxy"]
            assert entry["sessions_count"] == 2
            assert entry["kandev_task_id"] == "task-fixture"

        timeline = (await client.get(f"/api/runs/{proxy}/timeline")).json()["turns"]
        turns = [
            turn
            for stage in trace["children"]
            for session in stage["children"]
            for turn in session["children"]
        ]
        assert {turn["turn_id"] for turn in turns} == {turn["id"] for turn in timeline}
        matched = next(turn for turn in turns if turn["cache_bust"])
        legacy = next(turn for turn in turns if turn["is_compaction"])
        assert matched["duration_ms"] == 400
        assert matched["context_id"] == legacy["context_id"] == "ctx_1"
        assert matched["is_error"]
        failure = overview["problems"][0]
        assert failure == profile["problems"][0]
        assert failure["kind"] == "tool" and failure["turn_id"] == matched["turn_id"]
        assert failure["target"] == next(
            node["id"] for node in matched["children"] if node["is_error"]
        )
        assert any(node["kind"] == "mcp" for node in matched["children"])
        summary = (await client.get(f"/api/runs/{codex}/summary")).json()
        assert (
            summary["turns"] == 4 and summary["total_tokens"] == trace["total_tokens"]
        )
        assert summary["cost_partial"] and summary["cost_usd"] == trace["cost_usd"]
        page = (
            await client.get(
                f"/api/runs/{codex}/evidence",
                params={"target": failure["target"], "limit": 1},
            )
        ).json()
        assert page["total"] == 4 and page["turns"][0]["id"] == matched["id"]
        assert page["offset"] == 1 and page["turns"][0]["is_error"]
        first = (await client.get(f"/api/runs/{codex}/evidence?limit=1")).json()
        assert first["turns"][0]["id"] == legacy["id"]
        duplicate = (
            await client.get(
                f"/api/runs/{codex}/evidence?limit=1&target=turn:{duplicate_id}"
            )
        ).json()
        assert duplicate["target"] == matched["id"] and duplicate["offset"] == 1
        alias = (
            await client.get(
                f"/api/runs/{codex}/evidence?limit=1&target=op:{duplicate_id}:0&preview=true"
            )
        ).json()
        assert alias["target"] == failure["target"]
        exported = (await client.get(
            f"/api/runs/{codex}/evidence/export?target=op:{duplicate_id}:0"
        )).json()
        assert exported["scope"]["target"] == failure["target"]
        assert exported["provenance"]["paired_copy"] is True
        assert exported["provenance"]["source"] == "proxy"
        assert exported["operations"][0]["tool"] is None
        assert alias["operations"]["items"][0]["kind"] == "mcp"
        (operation,) = page["operations"]["items"]
        assert (
            operation["id"] == failure["target"]
            and operation["kind"] == "mcp"
            and operation["is_error"]
        )
        assert "test-secret" not in json.dumps(
            page
        ) and "kandev:list_tasks" not in json.dumps(page)
        replay = (
            await client.get(
                f"/api/runs/{codex}/evidence",
                params={"target": failure["target"], "preview": True},
            )
        ).json()
        [selected] = [op for op in replay["operations"]["items"] if "preview" in op]
        assert selected["id"] == failure["target"] and selected["truncated"]
        assert len(selected["preview"].encode()) <= 16_384
        assert "[REDACTED]" in selected["preview"] and "test-secret" not in json.dumps(
            replay
        )
        assert any(node["kind"] == "file_read" for node in legacy["children"])
        assert any(
            node["kind"] == "thinking" for turn in turns for node in turn["children"]
        )

        turn_detail = (
            await client.get(f"/api/turns/{matched['turn_id']}/detail")
        ).json()
        [mcp] = [block for block in turn_detail["blocks"] if block["kind"] == "mcp"]
        assert mcp["truncated"] and len(mcp["preview"].encode()) <= 16_384
        assert "[REDACTED]" in mcp["preview"] and "test-secret" not in mcp["preview"]
        assert turn_detail["cache_diff"] == {
            "json_path": "$.tools[0]",
            "unified_diff": "--- previous\n+++ current\n-old\n+new",
        }

        filtered = (
            await client.get(
                "/api/overview", params={"source": "codex", "period": "24h"}
            )
        ).json()
        assert (
            filtered["totals"]["turns"] == 2
        )  # Canonical matched proxy + new Codex response
        assert filtered["totals"]["unpriced_turns"] == 0
        assert all(
            point["timestamp"][14:19] == "00:00" for point in filtered["timeseries"]
        )
        assert (await client.get("/api/runs", params={"q": "no match"})).json() == []
        assert (await client.get("/api/turns/9999/detail")).status_code == 404


@pytest.mark.asyncio
async def test_bounded_pages_jump_without_analysis_or_replaying_history(
    tmp_path, monkeypatch
):
    db = tmp_path / "pages.db"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("proxy", "archive", "Synthetic")["id"]
        messages = []
        for index in range(7):
            messages.extend(
                {"role": "user", "content": f"private-{index}-{position}"}
                for position in range(5)
            )
            repo.write_turns(
                run,
                [
                    Turn(
                        Session(),
                        index,
                        "openai_chat",
                        usage=Usage(100, 8),
                        req_blob_id=repo.store_blob({"messages": messages}),
                    )
                ],
            )
    base = f"/api/runs/{run}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=web.create_app(db)), base_url="http://local"
    ) as client:
        trace = (await client.get(base + "/trace")).json()
        last = trace["root"]["children"][0]["children"][0]["children"][-1]
        target = last["children"][-1]["id"]
        reads = []
        read = Repository.read_blob

        def observe(repo, blob):
            reads.append(blob)
            return read(repo, blob)

        monkeypatch.setattr(Repository, "read_blob", observe)
        monkeypatch.setattr(
            "burndiff.web.api.analyze_run",
            lambda *a, **kw: pytest.fail("full analysis"),
        )
        monkeypatch.setattr(
            "burndiff.web.api.trace_tree", lambda *a, **kw: pytest.fail("full trace")
        )
        summary = (await client.get(base + "/summary")).json()
        assert summary["turns"] == 7 and summary["total_tokens"] == 756
        assert "root" not in summary and "findings" not in summary
        page = (await client.get(base + "/evidence?limit=2&offset=2")).json()
        assert [turn["turn_index"] for turn in page["turns"]] == [2, 3]
        assert page["operations"] is None and not reads
        jump = (
            await client.get(base + "/evidence", params={"limit": 2, "target": target})
        ).json()
        assert len(reads) == 2 and jump["offset"] == 6 and jump["target"] == target
        assert jump["operations"]["total"] == 5 and jump["operations"]["offset"] == 4
        assert [item["id"] for item in jump["operations"]["items"]] == [target]
        assert "private-" not in json.dumps(jump)
        preview = (
            await client.get(
                base + "/evidence", params={"target": target, "preview": True}
            )
        ).json()
        assert [
            op["preview"] for op in preview["operations"]["items"] if "preview" in op
        ] == ["private-6-4"]
        for query in ("limit=0", "limit=101", "offset=-1", "target=x"):
            assert (await client.get(base + "/evidence?" + query)).status_code == 422
        for invalid in ("turn:999", f"op:{last['turn_id']}:5"):
            assert (
                await client.get(base + "/evidence?target=" + invalid)
            ).status_code == 404


@pytest.mark.asyncio
async def test_selected_evidence_export_is_bounded_and_content_free(tmp_path):
    db = tmp_path / "export.db"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("codex", "private-key", "private-label")["id"]
        repo.write_turns(run, [Turn(
            Session("private-session"), 0, "private-provider", model="private-model",
            source_turn_id="private-turn", usage=Usage(100, 8, source="truncated"),
            meta={"provider_response_id": "private-id", "tags": {"stage": "private-stage"}},
            blocks=[Block("msg", "private-prompt", "user", token_count=4),
                    Block("tool_call", "private-command", tool_name="private-tool",
                          target_path="/private-path", args={"key": "private-secret"}, token_count=3)]
            + [Block("tool_result", "private-output", tool_name="exec_command",
                     token_count=12, is_error=True) for _ in range(32)],
        )])
        repo.complete_run(run, 0)
    async with web_client(db) as client:
        assert not (await client.get("/api/meta")).json().get("has_outcomes")
        path = f"/api/runs/{run}/evidence/export"
        response = await client.get(path + "?target=turn:1&preview=true&limit=100")
        assert response.status_code == 200 and len(response.content) < 8192
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["content-disposition"].startswith("attachment;")
        assert "private-" not in response.text
        data = response.json()
        assert data["schema_version"] == 1
        assert data["scope"] == {"run_id": run, "session_id": 1, "turn_id": 1, "target": "turn:1"}
        assert data["turn"]["total_tokens"] is None
        assert data["provenance"] == {"source": "codex", "usage": "truncated", "paired_copy": False}
        assert data["coverage"] == {
            "run_turns": 1, "turn_operations": 34, "offset": 0,
            "included": 30, "sized": 30, "omitted": 4,
        }
        assert len(data["operations"]) == 30 and data["operations"][1]["tool"] is None
        single = (await client.get(path + "?target=op:1:33")).json()
        assert single["coverage"]["offset"] == 33 and single["coverage"]["omitted"] == 33
        assert single["operations"] == [{
            "id": "op:1:33", "event": "tool_result", "tool": "exec_command",
            "exit_code": None, "direct_tokens": 12, "error_observed": True,
        }]
        assert (await client.get(path)).status_code == 422
        assert (await client.get(path + "?target=op:1:34")).status_code == 404
        assert (await client.get(path + "?target=turn:2")).status_code == 404


@pytest.mark.asyncio
async def test_replay_orders_sessions_and_previews_only_the_requested_event(tmp_path):
    db = tmp_path / "replay.db"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("codex", "synthetic", "Fixture")["id"]
        repo.write_turns(
            run,
            [
                Turn(
                    Session("plan"),
                    0,
                    "openai",
                    timestamp="2026-03-01T10:00:00Z",
                    meta={"tags": {"stage": "plan"}, "status_code": 429},
                    usage=Usage(),
                ),
                Turn(
                    Session("review"),
                    0,
                    "openai",
                    timestamp="2026-03-01T11:00:00+02:00",
                    meta={"tags": {"stage": "review"}, "latency_ms": 0},
                    usage=Usage(),
                    blocks=[
                        Block("msg", "private-message", "user"),
                        Block("tool_call", "private-command", tool_name="exec_command"),
                        Block(
                            "tool_result",
                            "Process exited with code 0",
                            tool_name="exec_command",
                        ),
                        Block("msg", "private-response", "assistant"),
                        Block(
                            "tool_call", "private-arguments", tool_name="private-tool"
                        ),
                        Block(
                            "tool_result",
                            "Process exited with code 7\nOutput:\nBearer synthetic-secret",
                            tool_name="exec_command",
                            is_error=True,
                        ),
                    ],
                ),
                Turn(
                    Session("plan"),
                    1,
                    "openai",
                    timestamp="invalid",
                    usage=Usage(),
                    is_compaction=True,
                    blocks=[Block("tool_result", "private-output", is_error=True)],
                ),
            ],
        )
        repo.complete_run(run, 0)
    base = f"/api/runs/{run}/evidence"
    async with web_client(db) as client:
        page = (await client.get(base)).json()
        review, plan, undated = page["turns"]
        assert review["stage"] == "review" and review["duration_ms"] == 0
        assert review["cost_usd"] is None and review["is_error"]
        assert [item["index"] for item in review["activity"]] == [0, 1, 2, 3, 5]
        assert (
            review["activity"][0]["role"] == "user"
            and review["activity"][3]["role"] == "assistant"
        )
        assert review["activity"][2]["exit_code"] == 0
        assert plan["is_error"] and plan["status_code"] == 429
        assert (
            undated["timestamp"] is None
            and undated["duration_ms"] is None
            and undated["is_compaction"]
        )
        assert (
            undated["activity"][0]["is_error"]
            and undated["activity"][0]["exit_code"] is None
        )
        target = f"op:{review['turn_id']}:5"
        jump = (await client.get(base, params={"target": target, "limit": 2})).json()
        assert jump["offset"] == 0 and jump["operations"]["offset"] == 4
        result = jump["operations"]["items"][1]
        assert (
            result["id"] == target and result["exit_code"] == 7 and result["is_error"]
        )
        assert "private-" not in json.dumps(
            [page, jump]
        ) and "preview" not in json.dumps(jump)
        assert (await client.get(base + "?preview=true")).status_code == 422
        detail = (
            await client.get(base, params={"target": target, "preview": True})
        ).json()
        assert "private-" not in json.dumps(
            detail
        ) and "synthetic-secret" not in json.dumps(detail)
        assert [
            op["preview"] for op in detail["operations"]["items"] if "preview" in op
        ] == ["Process exited with code 7\nOutput:\n[REDACTED]"]


def test_runs_uses_one_read_without_block_or_blob_access(tmp_path):
    import sqlite3

    from burndiff.web.api import runs

    with closing(connect(tmp_path / "light.sqlite")) as conn:
        repo = Repository(conn)
        ids = seed_demo(repo)
        statements = []

        def authorize(action, table, column, database, trigger):
            if action == sqlite3.SQLITE_READ and table in {"blocks", "blobs"}:
                return sqlite3.SQLITE_DENY
            return sqlite3.SQLITE_OK

        conn.set_authorizer(authorize)
        conn.set_trace_callback(statements.append)
        rows = runs(conn)

    assert {row["id"] for row in rows} == set(ids.values())
    assert len(statements) == 1
    assert {row["turns"] for row in rows} == {16}
