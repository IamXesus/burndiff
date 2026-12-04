import json
from contextlib import asynccontextmanager, closing

import httpx
import pytest
from typer.testing import CliRunner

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
async def test_demo_api_reports_only_confirmed_cache_busts(tmp_path):
    db = tmp_path / "demo.db"
    with closing(connect(db)) as conn:
        ids = seed_demo(Repository(conn))

    async with web_client(db) as client:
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
