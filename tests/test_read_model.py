from contextlib import closing
from datetime import UTC, datetime, timedelta, timezone

import pytest
from typer.testing import CliRunner

from burndiff.analysis import overview as reference
from burndiff.analysis import read_model
from burndiff.analysis.findings import _findings
from burndiff.analysis.pricing import CostAccumulator, load_pricing
from burndiff.analysis.quadratic import analyze_run, workflow_runs
from burndiff.cli import app
from burndiff.ir.db import connect
from burndiff.ir.models import Block, Session, Turn, Usage
from burndiff.ir.repo import Repository


def _assert_parity(projected, expected):
    if isinstance(expected, dict):
        assert projected.keys() == expected.keys()
        for key in expected:
            _assert_parity(projected[key], expected[key])
    elif isinstance(expected, (list, tuple)):
        assert len(projected) == len(expected)
        for left, right in zip(projected, expected, strict=True):
            _assert_parity(left, right)
    elif isinstance(expected, float):
        assert projected == pytest.approx(expected, rel=2e-13, abs=1e-14)
    else:
        assert projected == expected


def _write(repo, run, index, instant, *, model="gpt-5.2", session="one"):
    repo.write_turns(
        run,
        [
            Turn(
                Session(session),
                index,
                "openai_responses",
                timestamp=instant.isoformat() if instant else None,
                model=model,
                usage=Usage(10000, 50, 300, 1000),
                blocks=[Block("tool_result", "output", token_count=2000)],
                cache_bust_confirmed=index == 1,
                cache_bust_wasted_tokens=2000 if index == 1 else None,
                meta={"tags": {"stage": ("build", "review")[index % 2]}},
            )
        ],
    )


def test_overview_counts_every_event_beyond_highlights_once_per_run(tmp_path):
    with closing(connect(tmp_path / "groups.db")) as conn:
        repo = Repository(conn)
        for index in range(12):
            run = repo.upsert_run("proxy", f"group-{index}", "Fixture")["id"]
            for session in ("one", "two"):
                _write(repo, run, 1, None, session=session)
        catalog = load_pricing()
        read_model.sync_read_model(conn, catalog)
        data = read_model.query_overview(conn, catalog, None, None, "all", False)
        group = next(item for item in data["problem_groups"] if item["examples"][0]["kind"] == "cache")
        assert len(data["problems"]) == 10
        assert (group["events"], group["runs"]) == (24, 12)
        assert len({item["run_id"] for item in group["examples"]}) == 3


def test_v1_projection_is_rebuilt_with_problem_links(tmp_path):
    db = tmp_path / "upgrade.db"
    catalog = load_pricing()
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("proxy", "upgrade", "Fixture")["id"]
        _write(repo, run, 0, None)
        _write(repo, run, 1, None)
        read_model.sync_read_model(conn, catalog)
        with conn:
            conn.execute(
                "UPDATE workflow_summaries SET summary = json_remove(summary, '$[9]')"
            )
            conn.execute("PRAGMA user_version = 1")
    with closing(connect(db)) as conn:
        assert read_model.sync_read_model(conn, catalog) == 1
        data = read_model.query_overview(conn, catalog, None, None, "all", False)
        assert data["totals"]["turns"] == 2
        assert data["problems"][0]["kind"] == "cache"
        assert data["problems"][0]["number"] == 2
    with closing(connect(db)) as conn:
        assert read_model.sync_read_model(conn, catalog) == 0


def test_legacy_estimates_remain_readable_until_explicit_upgrade(tmp_path, monkeypatch):
    db = tmp_path / "legacy.db"
    catalog = load_pricing()
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("proxy", "older", "Older")["id"]
        _write(repo, run, 0, None)
        read_model.sync_read_model(conn, catalog)
        with conn:
            conn.execute("""
                UPDATE workflow_summaries SET summary = json_set(
                    json_remove(summary, '$[10]'), '$[9][0][4].kind', 'estimate'
                )
            """)
        with monkeypatch.context() as patch:
            patch.setattr(
                read_model,
                "analyze_run",
                lambda *a, **kw: pytest.fail("unexpected rebuild"),
            )
            data = read_model.query_overview(conn, catalog, None, None, "all", False)
            assert (
                data["legacy_estimates"] and data["problems"][0]["kind"] == "estimate"
            )
            assert read_model.sync_read_model(conn, catalog) == 0
        assert read_model.sync_read_model(conn, catalog, upgrade=True) == 1
        assert read_model.sync_read_model(conn, catalog, upgrade=True) == 0
        updated = read_model.query_overview(conn, catalog, None, None, "all", False)
        assert not updated["legacy_estimates"]
        assert updated["totals"] == data["totals"]
        assert updated["problems"][0]["reason"] == "large_direct"


def test_groups_keep_causes_and_count_only_actual_duplicates(tmp_path):
    with closing(connect(tmp_path / "observations.db")) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("codex", "observations", "Synthetic")["id"]
        repo.write_turns(
            run,
            [
                Turn(
                    Session(),
                    index,
                    "openai",
                    model="test",
                    usage=Usage(5000),
                    blocks=[
                        Block(
                            "tool_call",
                            "private",
                            tool_name="read_file",
                            args={"line": line},
                        ),
                        Block(
                            "file_read",
                            "private",
                            "tool",
                            "private-path",
                            "read_file",
                            args={"line": line},
                            token_count=2000 if index == 3 else 750,
                        ),
                        Block("msg", "private", token_count=5000 if index == 3 else 20),
                    ],
                )
                for index, line in enumerate([1, 2, 2, 3])
            ],
        )
        repo.complete_run(run, 0)
        catalog = load_pricing()
        read_model.sync_read_model(conn, catalog)
        data = read_model.query_overview(conn, catalog, "codex", "test", "all", False)
        groups = {
            group["examples"][0]["reason"]: group for group in data["problem_groups"]
        }
        assert groups["changed_args"]["events"] == 2
        assert groups["exact_read"]["events"] == groups["duplicate_args"]["events"] == 1
        loop = groups["duplicate_args"]["examples"][0]
        assert (loop["duplicate_count"], loop["streak_length"]) == (1, 4)
        findings, _, _ = _findings(analyze_run(conn, workflow_runs(conn)[0]))
        (streak,) = findings["thrashing_loop"]
        assert (
            streak["count"] == streak["duplicate_count"] == 1
            and streak["streak_length"] == 4
        )
        assert (
            loop["target"] == "op:3:0"
            and groups["exact_read"]["examples"][0]["repeat_of"] == "op:2:1"
        )
        assert groups["large_direct"]["examples"][0]["high_share"] is False
        assert groups["high_share"]["examples"][0]["direct_tokens"] == 750
        assert "private" not in str(groups)


def test_failed_commands_keep_duplicate_calls_and_high_share_without_savings(tmp_path):
    with closing(connect(tmp_path / "failed-commands.db")) as conn:
        repo = Repository(conn)
        run = repo.upsert_run("codex", "failures", "Synthetic")["id"]
        repo.write_turns(
            run,
            [
                Turn(
                    Session(),
                    index,
                    "openai",
                    usage=Usage(500),
                    blocks=[
                        Block(
                            "tool_call",
                            "test",
                            tool_name="exec_command",
                            args={"value": 1},
                            token_count=10,
                        ),
                        Block(
                            "tool_result",
                            "test",
                            "tool",
                            tool_name="exec_command",
                            args={"value": 1},
                            is_error=True,
                            token_count=100,
                        ),
                    ],
                )
                for index in range(3)
            ],
        )
        repo.complete_run(run, 0)
        catalog = load_pricing()
        read_model.sync_read_model(conn, catalog)
        data = read_model.query_overview(conn, catalog, None, None, "all", False)
        groups = {
            (example["kind"], example.get("reason")): group
            for group in data["problem_groups"]
            for example in group["examples"]
        }
        assert {key: group["events"] for key, group in groups.items()} == {
            ("command", None): 3,
            ("loop", "duplicate_args"): 2,
            ("output", "high_share"): 3,
        }
        assert groups["command", None]["examples"][0]["target"] == "op:1:1"
        loop = groups["loop", "duplicate_args"]["examples"][0]
        assert loop["target"] == "op:2:0"
        assert (loop["duplicate_count"], loop["streak_length"]) == (2, 3)
        output = groups["output", "high_share"]["examples"][0]
        assert output["high_share"] and output["target"] == "op:1:1"
        assert (output["direct_tokens"], output["tokens"], output["saved_tokens"]) == (
            100,
            300,
            0,
        )
        assert data["waste_summary"]["tokens"] == 30


def test_materialized_queries_match_reference_at_the_exact_hour_cutoff(
    tmp_path, monkeypatch
):
    end = datetime(2026, 12, 4, 17, 30, 2, tzinfo=UTC)
    periods = {"24h": 1, "7d": 7, "30d": 30}

    def cutoff(period):
        return end - timedelta(days=periods[period]) if period != "all" else None

    monkeypatch.setattr(reference, "period_cutoff", cutoff)
    monkeypatch.setattr(read_model, "period_cutoff", cutoff)
    monkeypatch.setenv("BURNDIFF_PRICING_PATH", str(tmp_path / "absent"))
    catalog = load_pricing()

    with closing(connect(tmp_path / "parity.db")) as conn:
        repo = Repository(conn)
        workflow = repo.upsert_run("proxy", "workflow", "Review PR")["id"]
        noise = repo.upsert_run("claude", "noise", "Noise")["id"]
        repo.complete_run(noise, 0)
        _write(repo, noise, 0, end)
        _write(repo, workflow, 0, cutoff("30d") - timedelta(microseconds=1))
        _write(repo, workflow, 1, cutoff("30d"), model="none-priced")
        _write(repo, workflow, 2, cutoff("7d"), model="none-priced")
        _write(repo, workflow, 3, cutoff("24h") - timedelta(microseconds=1))
        _write(
            repo, workflow, 4, cutoff("24h").astimezone(timezone(timedelta(hours=3)))
        )
        _write(repo, workflow, 0, None, session="two")
        assert read_model.sync_read_model(conn, catalog, use_cache=False) == 2

        for period in (*periods, "all"):
            for source, model, hide in [
                (None, None, False),
                ("proxy", None, True),
                ("proxy", "none-priced", False),
                ("claude", "gpt-5.2", False),
            ]:
                slices, facets = reference.read_slice(
                    conn, catalog, source, model, period, hide
                )
                totals, timeseries = reference.overview_budget(slices, period)
                result = read_model.query_overview(
                    conn, catalog, source, model, period, hide
                )
                _assert_parity(result["totals"], totals)
                _assert_parity(result["timeseries"], timeseries)
                assert result["facets"] == facets

                saved, costs = 0, CostAccumulator()
                for entry in slices:
                    _, _, waste = _findings(
                        analyze_run(
                            conn,
                            entry.run,
                            catalog,
                            turn_ids={row["id"] for row in entry.turns},
                        ),
                        total_costs=costs,
                    )
                    saved += waste["tokens"]
                _assert_parity(
                    result["waste_summary"],
                    {
                        "tokens": saved,
                        "cost_usd": costs.cost_usd,
                        "cost_partial": costs.cost_partial,
                        "unpriced_turns": costs.unpriced_turns,
                    },
                )
                matching, _ = reference.read_slice(
                    conn, catalog, source, model, period, hide, "review"
                )
                _assert_parity(
                    read_model.query_runs(
                        conn, catalog, source, model, period, hide, "review"
                    ),
                    [reference.summarize_slice(entry) for entry in matching],
                )


def test_read_only_dirty_overlay_handles_regrouping_and_deletion(tmp_path):
    db = tmp_path / "regroup.db"
    catalog = load_pricing()
    now = datetime.now(UTC)
    with closing(connect(db)) as writer:
        repo = Repository(writer)
        original = repo.upsert_run("proxy", "before", "Before")["id"]
        existing = repo.upsert_run(
            "proxy", "after", "Existing", meta={"kandev_task_id": "x"}
        )["id"]
        _write(repo, original, 0, now)
        _write(repo, existing, 0, now)
        assert read_model.sync_read_model(writer, catalog) == 2
        with writer:
            writer.execute(
                "UPDATE runs SET meta_json = ? WHERE id = ?",
                ('{"kandev_task_id":"x"}', original),
            )
        with closing(connect(db, read_only=True)) as reader:
            reader.execute("BEGIN")
            [run] = read_model.query_runs(reader, catalog, None, None, "all", False, "")
            assert run["run_ids"] == (original, existing)
            assert run["turns"] == 2
            assert (
                reader.execute("SELECT COUNT(*) FROM workflow_summaries").fetchone()[0]
                == 2
            )

        assert read_model.sync_read_model(writer, catalog) == 1
        with writer:
            writer.execute("DELETE FROM runs WHERE id = ?", (original,))
        assert read_model.sync_read_model(writer, catalog) == 1
        [run] = read_model.query_runs(writer, catalog, None, None, "all", False, "")
        assert run["run_ids"] == (existing,)
        assert run["turns"] == 1
        assert not writer.execute("PRAGMA foreign_key_check").fetchall()


def test_materialize_backfills_historical_blocks_without_marking_calls_as_exec(
    tmp_path,
):
    db = tmp_path / "legacy.db"
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run_id = repo.upsert_run("codex", "one", "One")["id"]
        repo.complete_run(run_id, 0)
        repo.write_turns(
            run_id,
            [
                Turn(
                    Session(),
                    0,
                    "openai",
                    usage=Usage(100),
                    blocks=[
                        Block("tool_call", "read a file", tool_name="read"),
                        Block(
                            "tool_call",
                            "expanded operation",
                            tool_name="expand",
                            token_count=17,
                        ),
                    ],
                ),
            ],
        )
        counts = conn.execute(
            "SELECT id, token_count FROM blocks ORDER BY id"
        ).fetchall()
        assert counts[0]["token_count"] > 0
        with conn:
            conn.execute(
                "UPDATE blocks SET token_count = NULL WHERE id = ?", (counts[0]["id"],)
            )
    runner = CliRunner()
    first = runner.invoke(app, ["materialize", "--db", str(db)])
    assert first.exit_code == 0, first.output
    assert "Backfilled 1 blocks. Materialized 1 workflows." in first.stdout
    second = runner.invoke(app, ["materialize", "--db", str(db)])
    assert second.exit_code == 0, second.output
    assert "Backfilled 0 blocks. Materialized 0 workflows." in second.stdout
    with closing(connect(db, read_only=True)) as conn:
        run = analyze_run(conn, workflow_runs(conn)[0])
    calls = run.sessions[0].blocks
    assert [(block.direct_tokens, block.from_exec) for block in calls] == [
        (counts[0]["token_count"], False),
        (17, True),
    ]


def test_filtered_waste_is_repriced_and_replaced_when_the_selected_turns_change(
    tmp_path, monkeypatch
):
    db = tmp_path / "filtered.db"
    pricing = tmp_path / "pricing.json"
    monkeypatch.setenv("BURNDIFF_PRICING_PATH", str(pricing))
    cutoff = datetime(2026, 12, 4, 17, tzinfo=UTC)
    monkeypatch.setattr(read_model, "period_cutoff", lambda _: cutoff)
    with closing(connect(db)) as conn:
        repo = Repository(conn)
        run_id = repo.upsert_run("proxy", "one", "One")["id"]
        _write(repo, run_id, 0, cutoff)
        _write(repo, run_id, 1, cutoff + timedelta(minutes=10))
        _write(repo, run_id, 2, cutoff + timedelta(minutes=20), model="unpriced")
        read_model.sync_read_model(conn, load_pricing())

    def overview():
        with closing(connect(db, read_only=True)) as reader:
            reader.execute("BEGIN")
            return read_model.query_overview(
                reader, load_pricing(), None, "gpt-5.2", "24h", False, db=db
            )

    calls = []
    analyze = read_model.analyze_run

    def observe(*args, **kwargs):
        calls.append(kwargs["turn_ids"])
        return analyze(*args, **kwargs)

    monkeypatch.setattr(read_model, "analyze_run", observe)
    initial = overview()
    assert initial["totals"]["turns"] == 2
    assert initial["waste_summary"]["cost_usd"] > 0
    assert overview() == initial
    assert calls == [{1, 2}]

    pricing.write_text('{"models":{"gpt-5.2":{"input":0,"cached_read":0,"output":0}}}')
    repriced = overview()
    assert repriced["waste_summary"] == {**initial["waste_summary"], "cost_usd": 0.0}
    assert repriced["totals"]["cost_usd"] == 0.0
    assert calls == [{1, 2}]

    cutoff += timedelta(microseconds=1)
    updated = overview()
    assert updated["totals"]["turns"] == 1
    assert updated["waste_summary"]["tokens"] < initial["waste_summary"]["tokens"]
    assert overview() == updated
    assert calls == [{1, 2}, {2}]
