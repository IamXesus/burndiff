import json
from contextlib import closing

from typer.testing import CliRunner

from burndiff.analysis.detectors import (
    file_reread,
    schema_tax,
    thrashing_loop,
    tool_output_explosion,
)
from burndiff.analysis.quadratic import analyze_run, workflow_runs
from burndiff.cli import app
from burndiff.demo import seed_demo
from burndiff.ir.db import connect
from burndiff.ir.repo import Repository


def test_demo_is_idempotent_preserves_user_run_and_archives_cache_evidence(tmp_path):
    with closing(connect(tmp_path / "demo.db")) as conn:
        repo = Repository(conn)
        user = repo.upsert_run("proxy", "kandev-mvp:v1", "v1")
        ids = seed_demo(repo)
        assert sorted(ids) == ["v1", "v2"]
        before = tuple(conn.iterdump())
        assert seed_demo(repo) == ids
        assert tuple(conn.iterdump()) == before
        assert (
            conn.execute("SELECT * FROM runs WHERE id = ?", (user["id"],)).fetchone()
            == user
        )

        reports = {
            run.version: analyze_run(conn, run)
            for run in workflow_runs(conn)
            if run.source == "demo"
        }
        reasons = set()
        for version, report in reports.items():
            for session in report.sessions:
                for turn in session.turns:
                    request = json.loads(repo.read_blob(turn["req_blob_id"]))
                    assert "messages" in request or "contents" in request
                    if version == "v1" and turn["cache_bust_reason"]:
                        reasons.add(turn["cache_bust_reason"])
        assert reasons == {
            "tool_order_changed",
            "tools_changed",
            "system_changed",
            "compaction_or_history_edit",
            "ttl_expired",
            "compaction",
            "cached_content_changed",
            "prefix_unavailable",
            "prefix_drift_unconfirmed",
        }
        for detector in (
            file_reread,
            schema_tax,
            thrashing_loop,
            tool_output_explosion,
        ):
            assert detector(reports["v1"])
            assert detector(reports["v2"]) == []


def test_demo_cli_report_and_compare_show_improved_workflow(tmp_path):
    runner = CliRunner()
    options = ["--db", str(tmp_path / "demo.db")]

    def invoke(*args):
        result = runner.invoke(app, [*options, *args], env={"COLUMNS": "150"})
        assert result.exit_code == 0, result.output
        return result.stdout

    assert invoke("demo", "--no-ui") == invoke("demo", "--no-ui")
    comparison = json.loads(invoke("compare", "v1", "v2", "--json"))
    assert comparison["flow"] == "kandev-mvp"
    assert set(comparison["stages"]) == {"plan", "dev", "review"}
    a, b = comparison["a"], comparison["b"]
    assert a["turns"] == b["turns"] == 16
    assert b["total_tokens"] <= 0.65 * a["total_tokens"]
    assert b["cache_hit_percent"] > a["cache_hit_percent"]
    assert a["cache_busts_count"] >= 2 and b["cache_busts_count"] == 0
    assert b["quadratic_tool_waste_tokens"] < a["quadratic_tool_waste_tokens"]
    rich = invoke("compare", "v1", "v2")
    assert "Flamegraph path" in rich and "plan → file_read" in rich

    report = invoke("report", str(comparison["a_run_ids"][0]))
    assert all(
        name in report
        for name in [
            "tool_output_explosion",
            "file_reread",
            "thrashing_loop",
            "schema_tax",
            "префикс недоступен",
        ]
    )
