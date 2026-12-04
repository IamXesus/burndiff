from contextlib import closing
from pathlib import Path

import pytest

from burndiff.analysis.detectors import (
    file_reread,
    schema_tax,
    thrashing_loop,
    tool_output_explosion,
)
from burndiff.analysis.prompt import prompt_blocks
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
    ("schema_tokens", "input_tokens", "called", "expected"),
    [
        (3, 200, False, None),
        (4, 200, True, (2.0, ())),
        (4, 200, False, (2.0, ("search",))),
        (5, 800, False, None),
        (1999, 200_000, False, None),
        (2000, 200_000, False, (1.0, ("search",))),
    ],
)
def test_schema_tax_requires_two_percent_or_two_thousand_tokens(
    schema_tokens, input_tokens, called, expected
):
    blocks = [_block("tool_schema", tool_name="search", tokens=schema_tokens)]
    if called:
        blocks += [_block("tool_call", tool_name="search")]
    turns = [{"input_tokens": value} for value in (20, input_tokens - 20)]
    findings = schema_tax(_run(SessionBurn(1, False, turns, blocks)))
    if expected is None:
        assert findings == []
    else:
        (finding,) = findings
        assert (finding.input_percent, finding.unused_tools) == expected


@pytest.mark.parametrize("repeat_args", [False, True])
def test_thrashing_recovers_exec_command_repetitions_and_failed_scripts(repeat_args):
    history = []
    for i, output in enumerate(
        [
            {"exit_code": 1},
            "Script failed in 0s\nOutput:\nTypeError",
            {"exit_code": 2},
        ]
    ):
        history.extend(
            [
                {
                    "type": "custom_tool_call",
                    "name": "exec",
                    "call_id": f"c{i}",
                    "input": f'await tools.exec_command({{cmd: "check {0 if repeat_args else i}"}})',
                },
                {
                    "type": "custom_tool_call_output",
                    "call_id": f"c{i}",
                    "output": output,
                },
            ]
        )
    with closing(connect(":memory:")) as conn:
        repo = Repository(conn)
        run_id = repo.upsert_run("proxy", "exec", "exec")["id"]
        blob = repo.store_blob({"input": history})
        repo.write_turns(
            run_id,
            [
                Turn(
                    Session(),
                    0,
                    "openai_responses",
                    usage=Usage(1000),
                    req_blob_id=blob,
                )
            ],
        )
        burn = analyze_run(conn, workflow_runs(conn)[0])
    (finding,) = thrashing_loop(burn)
    assert finding.tool_name == "exec_command"
    assert finding.repeated_args is repeat_args
    assert len(finding.calls) == 3 and all(call.is_error for call in finding.calls)


@pytest.mark.parametrize(
    "output",
    [
        [{"exit_code": 0, "error_class": "stdout"}, {"exit_code": 1}],
        'Script completed\nOutput:\n{"exit_code":0,"error_class":"stdout"}\n{"exit_code":1}',
    ],
)
def test_exec_batch_error_marks_only_results_with_identified_failures(output):
    history = [
        {
            "type": "custom_tool_call",
            "name": "exec",
            "call_id": "c1",
            "input": 'tools.exec_command({cmd:"check 1"}); tools.exec_command({cmd:"check 2"});',
        },
        {
            "type": "custom_tool_call_output",
            "call_id": "c1",
            "output": output,
        },
    ]
    blocks = dict(prompt_blocks("openai_responses", {"input": history}))
    for kind in ("call", "result"):
        assert blocks[kind, "c1", 0].is_error is False
        assert blocks[kind, "c1", 1].is_error is True
    history[1]["output"] = "Script failed in 0s\nOutput:\nTypeError"
    blocks = dict(prompt_blocks("openai_responses", {"input": history}))
    assert all(not blocks["call", "c1", i].is_error for i in range(2))
    assert blocks["result", "c1", 0].is_error


@pytest.mark.parametrize("filename", ["antigravity_sample.jsonl", "codex_sample.jsonl"])
def test_real_import_without_tool_declarations_has_no_schema_tax(filename):
    with closing(connect(":memory:")) as conn:
        import_file(Repository(conn), Path(__file__).parent / "fixtures" / filename)
        run = analyze_run(conn, workflow_runs(conn)[0])
    assert run.flamegraph.direct_tokens > 0
    assert schema_tax(run) == []
