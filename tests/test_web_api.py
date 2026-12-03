from contextlib import asynccontextmanager, closing

import httpx
import pytest
from typer.testing import CliRunner

from burndiff.cli import app
from burndiff.demo import seed_demo
from burndiff.ir.db import connect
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
        assert graph["root"]["children"]["file_read"]["value"] == (
            plan["children"]["file_read"]["quadratic_cost_usd"]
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

    def serve(path, host, port, *, open_browser):
        calls.append((path, host, port, open_browser))

    monkeypatch.setattr(web, "serve", serve)
    runner = CliRunner()
    env = {"BURNDIFF_DB_PATH": str(db)}
    result = runner.invoke(app, ["demo", "--no-ui"], env=env)
    assert result.exit_code == 0, result.output
    assert calls == []
    result = runner.invoke(app, ["demo"], env=env)
    assert result.exit_code == 0, result.output
    assert calls == [(db, "127.0.0.1", 8788, True)]
    result = runner.invoke(app, ["ui", "--no-open", "--port", "9876", "--db", str(db)])
    assert result.exit_code == 0, result.output
    assert calls[-1] == (db, "127.0.0.1", 9876, False)
