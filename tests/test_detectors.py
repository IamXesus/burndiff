from contextlib import closing
from pathlib import Path

import pytest

from burndiff.analysis.detectors import (
    file_reread,
    schema_tax,
    thrashing_loop,
    tool_output_explosion,
)
from burndiff.analysis.quadratic import (
    BlockBurn,
    FlameNode,
    RunBurn,
    SessionBurn,
    WorkflowRun,
    analyze_run,
    workflow_runs,
)
from burndiff.importers.base import import_file
from burndiff.ir.db import connect
from burndiff.ir.models import Block, Session, Turn, Usage
from burndiff.ir.repo import Repository


def _block(kind, *, session=1, tokens=0, direct=0, **kwargs):
    return BlockBurn(
        session,
        "default",
        kind,
        None,
        "synthetic",
        direct_tokens=direct,
        quadratic_tokens=tokens,
        **kwargs,
    )


def _run(*sessions):
    return RunBurn(
        WorkflowRun((1,), "run", "claude", None, None), list(sessions), FlameNode("run")
    )


@pytest.mark.parametrize(("other_tokens", "triggered"), [(8500, False), (8499, True)])
def test_tool_output_threshold_is_strict_and_savings_clip_to_500(
    other_tokens, triggered
):
    result = _block("tool_result", tokens=1500, direct=750, quadratic_cost_usd=0.003)
    run = _run(SessionBurn(1, False, [], [result, _block("msg", tokens=other_tokens)]))
    findings = tool_output_explosion(run)
    if triggered:
        (finding,) = findings
        assert finding.block is result
        assert finding.block.preview == "synthetic"
        assert finding.saved_tokens == 500
        assert finding.saved_cost_usd == pytest.approx(0.001)
    else:
        assert findings == []


@pytest.mark.parametrize(
    ("cross_session", "sidechain", "post", "cross"),
    [
        (False, False, True, False),
        (True, False, False, True),
        (False, True, True, True),
    ],
)
def test_file_reread_normalizes_paths_and_flags_boundaries(
    cross_session, sidechain, post, cross
):
    first = _block("file_read", target_path="./repo/../a.py", first_seen_turn=1)
    second = _block(
        "file_read",
        session=2 if cross_session else 1,
        target_path="src\\..\\a.py",
        first_seen_turn=4,
    )
    session = SessionBurn(
        1, sidechain, [{"turn_index": 3, "is_compaction": 1}], [first]
    )
    if cross_session:
        run = _run(session, SessionBurn(2, False, [], [second]))
    else:
        session.blocks.append(second)
        run = _run(session)
    (finding,) = file_reread(run)
    assert (finding.target_path, finding.count) == ("a.py", 2)
    assert (finding.post_compaction, finding.cross_subagent) == (post, cross)


@pytest.mark.parametrize(
    ("actions", "count", "repeated"),
    [
        ([("run", True, "a"), ("run", True, "b"), ("run", True, "c")], 1, False),
        (
            [
                ("run", True, "a"),
                ("read", False, "b"),
                ("run", True, "c"),
                ("run", True, "d"),
            ],
            0,
            False,
        ),
        ([("run", False, "a"), ("run", False, "b"), ("run", False, "a")], 1, True),
        ([("run", False, None)] * 3, 0, False),
    ],
)
def test_thrashing_requires_consecutive_tool_calls(actions, count, repeated):
    blocks = [
        _block("tool_call", tool_name=name, is_error=error, args_hash=args_hash)
        for name, error, args_hash in actions
    ]
    findings = thrashing_loop(_run(SessionBurn(1, False, [], blocks)))
    assert len(findings) == count
    if count:
        assert findings[0].tool_name == "run"
        assert findings[0].calls == blocks
        assert findings[0].repeated_args is repeated


def test_imported_tool_result_errors_mark_their_calls():
    with closing(connect(":memory:")) as conn:
        repo = Repository(conn)
        run_id = repo.upsert_run("codex", "synthetic", "fixture")["id"]
        repo.write_turns(
            run_id,
            [
                Turn(
                    Session(),
                    i,
                    "openai",
                    usage=Usage(100),
                    blocks=[
                        Block(
                            "tool_call", "fixture", tool_name="check", args={"case": i}
                        ),
                        Block(
                            "tool_result",
                            "failed",
                            tool_name="check",
                            args={"case": i},
                            is_error=True,
                        ),
                    ],
                )
                for i in range(3)
            ],
        )
        repo.complete_run(run_id, 0)
        run = analyze_run(conn, workflow_runs(conn)[0])
    (finding,) = thrashing_loop(run)
    assert len(finding.calls) == 3
    assert finding.repeated_args is False


@pytest.mark.parametrize(
    ("schema_tokens", "called", "expected"),
    [
        (40, True, None),
        (41, True, (20.5, ())),
        (4, False, (2.0, ("search",))),
    ],
)
def test_schema_tax_checks_strict_mean_share_or_unused_tool(
    schema_tokens, called, expected
):
    blocks = [_block("tool_schema", tool_name="search", tokens=schema_tokens)]
    if called:
        blocks += [_block("tool_call", tool_name="search")]
    turns = [{"input_tokens": value} for value in (20, 180)]
    findings = schema_tax(_run(SessionBurn(1, False, turns, blocks)))
    if expected is None:
        assert findings == []
    else:
        (finding,) = findings
        assert (finding.input_percent, finding.unused_tools) == expected


@pytest.mark.parametrize("filename", ["antigravity_sample.jsonl", "codex_sample.jsonl"])
def test_real_import_without_tool_declarations_has_no_schema_tax(filename):
    with closing(connect(":memory:")) as conn:
        import_file(Repository(conn), Path(__file__).parent / "fixtures" / filename)
        run = analyze_run(conn, workflow_runs(conn)[0])
    assert run.flamegraph.direct_tokens > 0
    assert schema_tax(run) == []
