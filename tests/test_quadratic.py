from contextlib import closing

import pytest

from burndiff.analysis.detectors import file_reread
from burndiff.analysis.prompt import prompt_blocks
from burndiff.analysis.quadratic import analyze_run, workflow_runs
from burndiff.ir.db import connect
from burndiff.ir.models import Block, Session, Turn, Usage
from burndiff.ir.repo import Repository


@pytest.fixture
def repo():
    with closing(connect(":memory:")) as conn:
        yield Repository(conn)


def _import(repo, turns):
    run_id = repo.upsert_run("claude", "synthetic", "example")["id"]
    repo.write_turns(run_id, turns)
    repo.complete_run(run_id, 0)
    return analyze_run(repo.conn, workflow_runs(repo.conn)[0])


def _turn(index, usage, *, compact=False, meta=None, blocks=()):
    return Turn(
        Session(),
        index,
        "anthropic",
        model="claude-sonnet-4",
        usage=usage,
        blocks=list(blocks),
        is_compaction=compact,
        meta=meta,
    )


def test_proxy_history_replay_is_one_block_then_new_file_read(repo, monkeypatch):
    monkeypatch.setattr(
        "burndiff.analysis.quadratic.count_tokens", lambda text: len(text) // 4
    )
    run_id = repo.upsert_run("proxy", "synthetic", "example")["id"]

    def read(call_id):
        return [
            {
                "role": "assistant",
                "content": [
                    {
                        "type": "tool_use",
                        "name": "read_file",
                        "id": call_id,
                        "input": {"path": "a.py"},
                    },
                ],
            },
            {
                "role": "user",
                "content": [
                    {
                        "type": "tool_result",
                        "tool_use_id": call_id,
                        "content": "text" * 1000,
                    },
                ],
            },
        ]

    history = read("first")

    def capture(index, messages):
        turn = _turn(index, Usage(2500))
        turn.req_blob_id = repo.store_blob({"messages": messages})
        repo.write_turns(run_id, [turn])
        return analyze_run(repo.conn, workflow_runs(repo.conn)[0])

    capture(0, history)
    replayed = capture(1, history + [{"role": "user", "content": "Continue."}])
    (block,) = [
        item for item in replayed.sessions[0].blocks if item.kind == "file_read"
    ]
    assert (block.first_seen_turn, block.last_seen_turn) == (0, 1)
    assert (block.direct_tokens, block.quadratic_tokens) == (1000, 2000)
    assert file_reread(replayed) == []

    repeated = capture(
        2, history + [{"role": "user", "content": "Continue."}] + read("second")
    )
    (finding,) = file_reread(repeated)
    assert [read.first_seen_turn for read in finding.reads] == [0, 2]
    leaf = (
        repeated.flamegraph.children["default"].children["file_read"].children["a.py"]
    )
    assert (leaf.direct_tokens, leaf.quadratic_tokens) == (2000, 4000)
    assert sum(
        item.run_percent for item in repeated.sessions[0].blocks
    ) == pytest.approx(100)

    capture(3, [{"role": "user", "content": "Another branch."}])
    branched = capture(4, history)
    (finding,) = file_reread(branched)
    assert [read.first_seen_turn for read in finding.reads] == [0, 2]


@pytest.mark.parametrize(
    ("provider", "message_key", "tools", "history"),
    [
        (
            "openai_chat",
            "messages",
            [{"type": "function", "function": {"name": "read_file"}}],
            [
                {
                    "role": "assistant",
                    "tool_calls": [
                        {
                            "id": "read",
                            "function": {
                                "name": "read_file",
                                "arguments": '{"path":"a.py"}',
                            },
                        }
                    ],
                },
                {"role": "tool", "tool_call_id": "read", "content": "fixture"},
            ],
        ),
        (
            "openai_responses",
            "input",
            [{"type": "function", "name": "read_file"}],
            [
                {
                    "type": "function_call",
                    "name": "read_file",
                    "call_id": "read",
                    "arguments": '{"path":"a.py"}',
                },
                {
                    "type": "function_call_output",
                    "call_id": "read",
                    "output": "fixture",
                },
            ],
        ),
        (
            "gemini",
            "contents",
            [{"functionDeclarations": [{"name": "read_file"}]}],
            [
                {
                    "role": "model",
                    "parts": [
                        {
                            "functionCall": {
                                "name": "read_file",
                                "args": {"path": "a.py"},
                            }
                        }
                    ],
                },
                {
                    "role": "user",
                    "parts": [
                        {
                            "functionResponse": {
                                "name": "read_file",
                                "response": "fixture",
                            }
                        }
                    ],
                },
            ],
        ),
    ],
)
def test_proxy_provider_archives_recover_schema_call_and_file_result(
    provider, message_key, tools, history
):
    blocks = [
        block
        for _, block in prompt_blocks(provider, {"tools": tools, message_key: history})
    ]
    assert [(block.kind, block.tool_name, block.target_path) for block in blocks] == [
        ("tool_schema", "read_file", None),
        ("tool_call", "read_file", "a.py"),
        ("file_read", "read_file", "a.py"),
    ]
    assert blocks[-1].content == "fixture"


def test_four_turn_uncached_then_fully_cached_cost(repo, monkeypatch):
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", "")
    monkeypatch.setattr("burndiff.analysis.quadratic.count_tokens", lambda _: 1000)
    run = _import(
        repo,
        [
            _turn(0, Usage(1000), blocks=[Block("msg", "synthetic")]),
            *[_turn(i, Usage(1000, cached_read_tokens=1000)) for i in range(1, 4)],
        ],
    )
    (block,) = run.sessions[0].blocks
    assert (block.direct_tokens, block.quadratic_tokens) == (1000, 4000)
    assert block.quadratic_cost_usd == pytest.approx(0.0039)
    assert block.session_percent == block.run_percent == 100
    assert run.flamegraph.quadratic_cost_usd == pytest.approx(0.0039)


def test_compaction_excludes_boundary_from_prior_blocks_and_handles_index_gaps(
    repo, monkeypatch
):
    monkeypatch.setattr("burndiff.analysis.quadratic.count_tokens", lambda _: 10)
    run = _import(
        repo,
        [
            _turn(0, Usage(100), blocks=[Block("msg", "before")]),
            _turn(2, Usage(100)),
            _turn(4, Usage(100), compact=True, blocks=[Block("msg", "compacted")]),
            _turn(5, Usage(100)),
        ],
    )
    before, after = run.sessions[0].blocks
    assert (before.last_seen_turn, before.quadratic_tokens) == (2, 20)
    assert (after.first_seen_turn, after.last_seen_turn, after.quadratic_tokens) == (
        4,
        5,
        20,
    )


@pytest.mark.parametrize(
    ("extra_block", "expected"), [(False, 0.0033), (True, 0.00165)]
)
def test_partial_hit_blends_both_write_tiers_and_caps_input_budget(
    repo, monkeypatch, extra_block, expected
):
    monkeypatch.setattr("burndiff.analysis.quadratic.count_tokens", len)
    run = _import(
        repo,
        [
            _turn(
                0,
                Usage(2000, 999, 500, 800),
                meta={"cache_write_1h_tokens": 600},
                blocks=[Block("msg", "x" * 1000)]
                + [Block("msg", "y" * 3000)] * extra_block,
            )
        ],
    )
    assert run.sessions[0].blocks[0].quadratic_cost_usd == pytest.approx(expected)
    assert run.flamegraph.quadratic_cost_usd == pytest.approx(
        0.0066 if extra_block else expected
    )


def test_empty_and_zero_usage_never_invent_cost(repo):
    run = _import(repo, [])
    assert run.flamegraph.quadratic_tokens == run.flamegraph.quadratic_cost_usd == 0
    run = _import(repo, [_turn(0, Usage(), blocks=[Block("msg", "fixture")])])
    (block,) = run.sessions[0].blocks
    assert block.quadratic_cost_usd == 0
    assert block.run_percent == 100


def test_unknown_cost_marks_only_lifetimes_that_overlap_it(repo, monkeypatch):
    monkeypatch.setattr("burndiff.analysis.quadratic.count_tokens", len)
    unknown = _turn(0, Usage(10), blocks=[Block("msg", "unknown", "user")])
    unknown.model = "synthetic-unknown"
    known_zero = _turn(
        1, Usage(), compact=True, blocks=[Block("msg", "zero", "assistant")]
    )
    run = _import(repo, [unknown, known_zero])
    first, second = run.sessions[0].blocks
    assert first.quadratic_cost_usd == second.quadratic_cost_usd == 0.0
    assert not first.cost_known
    assert second.cost_known
    assert not run.flamegraph.cost_known
    assert (
        run.flamegraph.children["default"]
        .children["msg"]
        .children["assistant"]
        .cost_known
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("proxy_first", [False, True])
async def test_kandev_dedupe_keeps_partial_codex_blocks_legacy_context_and_neon(
    tmp_path,
    proxy_first,
):
    import httpx

    from burndiff.analysis.compare import compare, summarize
    from burndiff.web.app import create_app

    db = tmp_path / "dedupe.db"
    meta = {"kandev_task_id": "task-1"}
    with closing(connect(db)) as conn:
        repo = Repository(conn)

        def proxy():
            run_id = repo.upsert_run("proxy", "kandev:task-1", "Task", meta=meta)["id"]
            for index, (response, count) in enumerate(
                (
                    ("resp_1", 100),
                    ("ctx-1", 150),
                    ("resp_retry", 175),
                )
            ):
                req_blob_id = repo.store_blob(
                    {"input": [{"role": "user", "content": response}]}
                )
                repo.write_turns(
                    run_id,
                    [
                        Turn(
                            Session(),
                            index,
                            "openai_responses",
                            source_turn_id=response,
                            usage=Usage(count, 5),
                            req_blob_id=req_blob_id,
                        ),
                    ],
                )
            return run_id

        def codex():
            run_id = repo.upsert_run("codex", "rollout", "Codex", meta=meta)["id"]
            responses = [
                ("resp_1", 101),
                ("resp_2", 200),
                *(("ctx-1", count) for count in (11993, 12253, 12399)),
            ]
            repo.write_turns(
                run_id,
                [
                    Turn(
                        Session(),
                        index,
                        "openai",
                        source_turn_id=response,
                        usage=Usage(count, 5),
                        blocks=[Block("msg", f"Codex {count}", "user")],
                        meta={"turn_id": "ctx-1"}
                        | ({"provider_response_id": response} if index == 0 else {}),
                    )
                    for index, (response, count) in enumerate(responses)
                ],
            )
            repo.write_turns(
                run_id,
                [
                    Turn(
                        Session("overlap-only"),
                        0,
                        "openai",
                        source_turn_id="resp_retry",
                        usage=Usage(176, 5),
                        meta={"provider_response_id": "resp_retry"},
                    )
                ],
            )
            repo.complete_run(run_id, 0)
            return run_id

        if proxy_first:
            proxy_id, codex_id = proxy(), codex()
        else:
            codex_id, proxy_id = codex(), proxy()
        neon = repo.upsert_run("antigravity", "neon", "Neon", meta=meta)["id"]
        repo.write_turns(
            neon,
            [
                Turn(
                    Session(),
                    0,
                    "antigravity",
                    source_turn_id="resp_1",
                    usage=Usage(500, 5),
                    blocks=[Block("msg", "Neon independent", "user")],
                ),
            ],
        )
        repo.complete_run(neon, 0)
        [run] = workflow_runs(conn)
        assert set(run.run_ids) == {proxy_id, codex_id, neon}
        assert run.sources == ("antigravity", "codex", "proxy")
        assert run.run_kind == "kandev"
        burn = analyze_run(conn, run)
        expected = [100, 150, 175, 200, 500, 11993, 12253, 12399]
        assert (
            sorted(
                turn["input_tokens"]
                for session in burn.sessions
                for turn in session.turns
            )
            == expected
        )
        assert len(burn.sessions) == 3
        assert {
            block.preview for session in burn.sessions for block in session.blocks
        } >= {
            "Codex 200",
            "Codex 11993",
            "Codex 12253",
            "Codex 12399",
            "Neon independent",
        }
        assert summarize(burn)[0].input_tokens == sum(expected)
        comparison = compare(conn, str(proxy_id), str(codex_id))
        assert comparison["a"]["input_tokens"] == sum(expected)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=create_app(db)),
        base_url="http://test",
    ) as client:
        response = await client.get(f"/api/runs/{codex_id}/timeline")
    assert response.status_code == 200
    assert sorted(turn["input_tokens"] for turn in response.json()["turns"]) == expected
