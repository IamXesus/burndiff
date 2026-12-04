from contextlib import closing

import pytest
from typer.testing import CliRunner

from burndiff.analysis.compare import compare
from burndiff.analysis.detectors import file_reread
from burndiff.analysis.pricing import cost_usd, load_pricing
from burndiff.analysis.quadratic import analyze_run, workflow_runs
from burndiff.cli import app
from burndiff.ir.classify import classify_proxy_request
from burndiff.ir.db import connect
from burndiff.ir.models import Session, Turn, Usage
from burndiff.ir.repo import Repository
from burndiff.proxy.ingest import _store


def _capture(
    repo, *, name, usage, stage="plan", flow="flow-1", version="v1", request=None
):
    tags = {
        "flow": flow,
        "ver": version,
        "stage": stage,
        "run": name,
        "session": "local",
    }
    model = "claude-sonnet-4"
    turn = Turn(
        Session(),
        0,
        "anthropic",
        model=model,
        usage=usage,
        meta={
            "tags": tags,
            "message_lineage_hashes": [],
            "explicit_keys": sorted(tags),
        },
        cost_usd=cost_usd(model, usage),
    )
    classification = classify_proxy_request("anthropic", request or {}, tags)
    _store(repo, turn, request, classification, classification.run_key, load_pricing())
    return turn


def test_compare_and_report_count_only_proven_bust_and_show_opaque_prefix(tmp_path):
    db = tmp_path / "run.db"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        _capture(repo, name="short", usage=Usage(300), request={"system": "Before"})
        drift = _capture(
            repo, name="short", usage=Usage(300), request={"system": "After"}
        )
        _capture(
            repo,
            name="confirmed",
            usage=Usage(8000, cache_write_tokens=8000),
            version="v2",
        )
        lost = _capture(repo, name="confirmed", usage=Usage(8000), version="v2")
        result = compare(conn, "v1", "v2")

    assert drift.cache_bust_reason == "prefix_drift_unconfirmed"
    assert result["a"]["cache_busts_count"] == 0
    assert result["b"]["cache_busts_count"] == result["delta"]["cache_busts_count"] == 1
    assert lost.cache_bust_wasted_tokens == 8000
    assert lost.cache_bust_reason == "prefix_unavailable"
    assert lost.cache_bust_jsonpath is None

    runner = CliRunner()
    before = runner.invoke(
        app,
        ["--db", str(db), "report", str(result["a_run_ids"][0])],
        env={"COLUMNS": "140"},
    )
    after = runner.invoke(
        app,
        ["--db", str(db), "report", str(result["b_run_ids"][0])],
        env={"COLUMNS": "140"},
    )
    assert before.exit_code == after.exit_code == 0, (before.output, after.output)
    assert "prefix_drift_unconfirmed" not in before.output
    assert "prefix_unavailable" in after.output
    assert "префикс недоступен" in after.output
    assert "8,000" in after.output


def test_version_groups_use_median_p90_and_disambiguate_flow():
    with closing(connect(":memory:")) as conn:
        repo = Repository(conn)
        _capture(repo, name="A", stage="plan", usage=Usage(100, 10, 40, 20))
        _capture(repo, name="A", stage="dev", usage=Usage(200, 30))
        _capture(repo, name="B", usage=Usage(500, 60), version="v1")
        _capture(repo, name="C", usage=Usage(250, 50), version="v2")
        _capture(repo, name="D", flow="elsewhere", usage=Usage(900), version="v1")
        automatic = compare(conn, "v1", "v2")
        assert automatic["flow"] == "flow-1"
        assert automatic["mode"] == "group"
        assert automatic["a_run_ids"] == [1, 3]
        assert automatic["a"]["total_tokens"] == {"median": 450, "p90": 538}
        assert automatic["b"]["total_tokens"] == {"median": 300, "p90": 300}
        assert automatic["delta"]["total_tokens"] == {"median": -150, "p90": -238}
        assert automatic["stages"]["dev"]["a"]["total_tokens"] == {
            "median": 115,
            "p90": 207,
        }

        _capture(repo, name="E", flow="elsewhere", usage=Usage(600), version="v2")
        with pytest.raises(ValueError, match="Specify --flow"):
            compare(conn, "v1", "v2")
        assert compare(conn, "v1", "v2", "flow-1") == automatic
        numeric = compare(conn, "2", "4")
        assert numeric["mode"] == "single"
        assert numeric["a"]["input_tokens"] == 300
        assert numeric["a"]["cached_tokens"] == 40
        assert numeric["a"]["uncached_tokens"] == 240
        assert numeric["a"]["cache_write_tokens"] == 20
        assert numeric["a"]["output_tokens"] == 40
        assert numeric["a"]["cache_hit_percent"] == pytest.approx(100 * 40 / 300)


def test_stage_shards_merge_and_flamegraph_deltas_align_by_path(monkeypatch):
    monkeypatch.setattr("burndiff.analysis.quadratic.count_tokens", len)
    monkeypatch.setattr("burndiff.ir.repo.count_tokens", len)
    request = {
        "messages": [
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "name": "read_file",
                        "id": "read",
                        "input": {"path": "a.py"},
                    },
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": "read",
                        "content": "synthetic",
                    },
                ],
            },
        ]
    }
    with closing(connect(":memory:")) as conn:
        repo = Repository(conn)
        for stage in ("plan", "dev"):
            _capture(repo, name="A", stage=stage, usage=Usage(100), request=request)
        _capture(
            repo,
            name="B",
            stage="plan",
            usage=Usage(100),
            request=request,
            version="v2",
        )
        run = analyze_run(conn, workflow_runs(conn)[0])
        (finding,) = file_reread(run)
        assert finding.count == 2 and finding.cross_subagent
        assert [
            block.run_percent
            for session in run.sessions
            for block in session.blocks
            if block.kind == "file_read"
        ] == pytest.approx([18.75, 18.75])
        result = compare(conn, "v1", "v2")
        # A second baseline run contributes the same plan frame as the first.
        _capture(repo, name="C", stage="plan", usage=Usage(100), request=request)
        grouped = compare(conn, "v1", "v2", include_flamegraphs=True)
    assert result["a"]["re_reads"] == 1
    assert result["stages"]["dev"]["delta"]["re_reads"] == -1
    leaf = next(
        row
        for row in result["flamegraph_deltas"]
        if row["path"] == ("dev", "file_read", "a.py")
    )
    assert leaf["direct_tokens"] == leaf["quadratic_tokens"] == -9
    assert leaf["quadratic_cost_usd"] == pytest.approx(-0.000027)
    graph = grouped["flamegraphs"]["a"]
    assert grouped["mode"] == "group"
    assert (
        graph["quadratic_tokens"]
        == 3 * run.flamegraph.children["plan"].quadratic_tokens
    )
    plan_read = graph["children"]["plan"]["children"]["file_read"]["children"]["a.py"]
    assert plan_read["quadratic_tokens"] == 18
