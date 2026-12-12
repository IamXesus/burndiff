import json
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
async def test_overview_prefix_and_cache_match_full_replay(tmp_path, monkeypatch):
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
    assert [item["kind"] for item in overview] == ["command", "tool", "cache"]
    command, unknown, cache = overview
    assert command["code"] == 7 and command["tool"] == "exec_command"
    assert unknown["code"] is None and unknown["tool"] is None
    assert cache["reason"] is None and cache["tokens"] == 50
    assert filtered == [unknown, cache]
    assert scoped["problem_groups"] == [
        {"events": 1, "runs": 1, "examples": [item]} for item in filtered
    ]
    assert trace["problems"] == overview
    assert "private-" not in json.dumps(overview)
    turns = trace["root"]["children"][0]["children"][0]["children"]
    instructions, skill, result = turns[0]["children"]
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
        assert [item["kind"] for item in highlights] == ["command", "cache", "estimate"]
        assert highlights[0]["code"] == 1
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
                    Block("file_read", "b" * 1000, target_path="data/example.txt"),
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
                            "second",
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
                    meta={"provider_response_id": "resp_1", "turn_id": "ctx_1"},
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

    async with web_client(db) as client:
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
        assert failure["target"] == next(node["id"] for node in matched["children"] if node["is_error"])
        assert any(node["kind"] == "mcp" for node in matched["children"])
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
