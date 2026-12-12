import json
from contextlib import closing
from io import BytesIO
from pathlib import Path

import pytest

from burndiff.importers.base import Format, JsonlRecords, import_file
from burndiff.ir.db import connect
from burndiff.ir.repo import Repository

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def repo(tmp_path):
    with closing(connect(tmp_path / "import.db")) as conn:
        yield Repository(conn)


def _rows(repo, sql):
    return [tuple(row) for row in repo.conn.execute(sql)]


def _write(path, records):
    path.write_text(
        "".join(json.dumps(record) + "\n" for record in records), encoding="utf-8"
    )
    return path


def test_antigravity_usage_checkpoint_and_positional_tool_results(repo):
    result = import_file(repo, FIXTURES / "antigravity_sample.jsonl")
    assert result.source is Format.ANTIGRAVITY
    assert result.warnings == 1
    assert _rows(
        repo,
        """
        SELECT input_tokens, cached_read_tokens, cache_write_tokens, output_tokens,
               usage_source, is_compaction FROM turns
    """,
    ) == [(42711, 32872, 0, 502, "provider", 1)]
    assert _rows(
        repo,
        """
        SELECT kind, tool_name, target_path, preview_200c, first_seen_turn, last_seen_turn
        FROM blocks WHERE kind IN ('tool_result', 'file_read') ORDER BY block_index
    """,
    ) == [
        ("file_read", "read_file", "fixtures/example.txt", "Fixture contents.", 0, 0),
        ("tool_result", "search", None, "One match.", 0, 0),
        ("tool_result", "check", None, "Check complete.", 0, 0),
    ]


def test_antigravity_real_step_fields_and_error_markers(repo, tmp_path):
    log = _write(
        tmp_path / "transcript.jsonl",
        [
            {"type": "USER_INPUT", "content": "Check the fixture"},
            {
                "type": "PLANNER_RESPONSE",
                "created_at": "2026-01-01T10:00:00Z",
                "thinking": "Inspect the fixture",
                "content": "Checking now",
                "input_tokens": 14,
                "output_tokens": 7,
                "cache_read_tokens": 20,
            },
            {"type": "GENERIC", "content": "retry", "status": "ERROR"},
            {"type": "GENERIC", "content": "timeout", "error": {"code": 1}},
            {"type": "GENERIC", "content": "failure", "is_error": True},
            {"type": "GENERIC", "content": "success", "status": "OK", "error": ""},
            {
                "step": {
                    "type": "PLANNER_RESPONSE",
                    "createdAt": "2026-01-01T10:00:10Z",
                    "plannerResponse": {"text": "Done"},
                }
            },
        ],
    )
    assert import_file(repo, log).source is Format.ANTIGRAVITY
    assert _rows(repo, "SELECT timestamp FROM turns ORDER BY turn_index") == [
        ("2026-01-01T10:00:00Z",),
        ("2026-01-01T10:00:10Z",),
    ]
    assert _rows(
        repo, "SELECT input_tokens, output_tokens FROM turns WHERE turn_index = 0"
    ) == [
        (34, 7),
    ]
    assert _rows(
        repo, "SELECT kind, role, preview_200c, is_error FROM blocks ORDER BY id"
    ) == [
        ("msg", "user", "Check the fixture", 0),
        ("thinking", "assistant", "Inspect the fixture", 0),
        ("msg", "assistant", "Checking now", 0),
        ("tool_result", "tool", "retry", 1),
        ("tool_result", "tool", "timeout", 1),
        ("tool_result", "tool", "failure", 1),
        ("tool_result", "tool", "success", 0),
        ("msg", "assistant", "Done", 0),
    ]


@pytest.mark.parametrize(
    ("filename", "metadata_key"),
    [
        ("codex_sample.jsonl", "turn_id"),
        ("claude_sample.jsonl", "cache_write_1h_tokens"),
    ],
)
def test_retagged_import_preserves_turn_metadata_and_redacts_run_tags(
    repo, tmp_path, filename, metadata_key
):
    path = FIXTURES / filename
    if metadata_key == "cache_write_1h_tokens":
        records = [json.loads(line) for line in path.read_text().splitlines()]
        for record in records:
            usage = record.get("message", {}).get("usage", {})
            if usage.get("cache_creation_input_tokens"):
                usage["cache_creation"] = {"ephemeral_1h_input_tokens": 200}
        path = _write(tmp_path / filename, records)
    original = import_file(repo, path, tags={"flow": " example ", "stage": "plan"})
    before = _rows(repo, "SELECT id, meta_json FROM turns ORDER BY id")
    assert any(metadata_key in json.loads(meta or "{}") for _, meta in before)
    repeat = import_file(repo, path, tags={"stage": "dev", "run": "sk-fixture-secret"})
    assert repeat.run_id == original.run_id
    assert repeat.already_imported and repeat.tags_updated
    assert _rows(repo, "SELECT id, meta_json FROM turns ORDER BY id") == before
    [(label, meta)] = _rows(repo, "SELECT label, meta_json FROM runs")
    assert label == "[REDACTED]"
    assert json.loads(meta) == {
        "tags": {"flow": "example", "stage": "dev", "run": "[REDACTED]"}
    }
    old_dump = tuple(repo.conn.iterdump())
    assert not import_file(repo, path).tags_updated
    assert tuple(repo.conn.iterdump()) == old_dump


def test_codex_two_responses_one_task_turn_with_mirrored_usage(repo):
    result = import_file(repo, FIXTURES / "codex_sample.jsonl")
    assert result.source is Format.CODEX
    assert _rows(
        repo,
        """
        SELECT source_turn_id, input_tokens, cached_read_tokens, output_tokens,
               json_extract(meta_json, '$.turn_id'), is_compaction,
               json_extract(meta_json, '$.provider_response_id')
        FROM turns ORDER BY turn_index
    """,
    ) == [
        ("resp_1", 22003, 0, 160, "t1", 0, "resp_1"),
        ("resp_2", 24761, 22144, 54, "t1", 1, "resp_2"),
    ]
    blocks = _rows(
        repo,
        """
        SELECT t.turn_index, b.preview_200c, b.blob_id
        FROM blocks AS b JOIN turns AS t ON t.id = b.turn_id
        WHERE b.kind = 'tool_result' ORDER BY t.turn_index
    """,
    )
    assert [(index, text) for index, text, _ in blocks] == [
        (0, "same output"),
        (1, "same output"),
    ]
    assert blocks[0][2] == blocks[1][2]


def test_codex_mirror_before_modern_record_uses_authoritative_usage(repo, tmp_path):
    last = {"input_tokens": 44, "cached_input_tokens": 17, "output_tokens": 6}
    total = last | {"total_tokens": 50}
    mirror = {
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "info": {
                "last_token_usage": last | {"cached_input_tokens": 0},
                "total_token_usage": total,
            },
        },
    }
    modern = {
        "type": "event_msg",
        "payload": {
            "type": "token_usage_record",
            "response_id": "response-demo",
            "usage": last,
            "thread_token_usage": total,
        },
    }
    import_file(repo, _write(tmp_path / "modern.jsonl", [mirror, modern, modern]))
    assert _rows(repo, "SELECT source_turn_id, cached_read_tokens FROM turns") == [
        ("response-demo", 17),
    ]


def test_legacy_codex_deduplicates_cumulative_totals(repo, tmp_path):
    usage = {"input_tokens": 70, "cached_input_tokens": 21, "output_tokens": 5}
    info = {
        "last_token_usage": usage,
        "total_token_usage": usage | {"total_tokens": 75},
    }
    event = {"type": "event_msg", "payload": {"type": "token_count", "info": info}}
    import_file(repo, _write(tmp_path / "legacy.jsonl", [event, event]))
    assert _rows(
        repo, "SELECT input_tokens, cached_read_tokens, output_tokens FROM turns"
    ) == [
        (70, 21, 5),
    ]


def test_snapshot_uses_only_inputs_before_each_usage_record(repo, tmp_path):
    usage = {"type": "token_usage_record", "payload": {"usage": {"in": 10, "out": 5}}}
    path = _write(tmp_path / "sample.jsonl", [
        {"type": "turn_context", "payload": {"model": "first", "effort": "high"}},
        usage,
        {"type": "turn_context", "payload": {"cwd": "/private/work", "cli_version": "sk-private"}},
        {"type": "response_item", "payload": {"type": "message", "role": "developer", "content": "<skills_instructions>private"}},
        {"type": "additional_tools", "payload": {"tools": [{"name": "private"}]}},
        usage,
        {"type": "response_item", "payload": {"type": "message", "role": "system", "content": "later"}},
    ])
    import_file(repo, path)
    first, second = _rows(repo, "SELECT model, meta_json FROM turns ORDER BY turn_index")
    assert first[0] == "first" and json.loads(first[1]) == {"reasoning_effort": "high"}
    assert second[0] is None and "private" not in second[1]
    config = json.loads(second[1])["config_v1"]
    assert set(config) == {"project", "skills", "schemas"}
    assert config["project"].startswith("cwd-")


def test_claude_groups_assistant_fragments_and_separates_sidechain(repo):
    result = import_file(repo, FIXTURES / "claude_sample.jsonl")
    assert result.source is Format.CLAUDE
    assert _rows(
        repo,
        """
        SELECT s.is_sidechain, t.source_turn_id, t.input_tokens, t.cached_read_tokens,
               t.cache_write_tokens, t.output_tokens, t.is_compaction
        FROM turns AS t JOIN sessions AS s ON s.id = t.session_id ORDER BY s.is_sidechain
    """,
    ) == [(0, "msg_01", 14940, 14500, 320, 45, 1), (1, "msg_02", 20, 0, 0, 5, 0)]
    assert _rows(
        repo,
        """
        SELECT b.kind, b.target_path, b.preview_200c
        FROM blocks AS b JOIN turns AS t ON t.id = b.turn_id
        WHERE t.source_turn_id = 'msg_01' ORDER BY b.block_index
    """,
    ) == [
        ("msg", None, "Read the fixture."),
        ("msg", None, "Reading it now."),
        ("tool_call", "fixtures/example.txt", '{"file_path":"fixtures/example.txt"}'),
        ("file_read", "fixtures/example.txt", "Fixture contents."),
    ]


def test_antigravity_prefer_full_sibling(repo, tmp_path):
    short = _write(tmp_path / "transcript.jsonl", [{"type": "PLANNER_RESPONSE"}])
    full = tmp_path / "transcript_full.jsonl"
    full.write_bytes((FIXTURES / "antigravity_sample.jsonl").read_bytes())
    short_run = import_file(repo, short)
    full_run = import_file(repo, short, prefer_full=True)
    assert short_run.run_id != full_run.run_id
    assert _rows(repo, "SELECT label FROM runs ORDER BY id") == [
        ("transcript.jsonl",),
        ("transcript_full.jsonl",),
    ]
    assert _rows(repo, "SELECT usage_source FROM turns ORDER BY id") == [
        ("estimated",),
        ("provider",),
    ]


def test_jsonl_iteration_is_lazy_and_skips_malformed_records():
    stream = BytesIO(b'{"step":1}\ninvalid\n[]\n\xff\n\n{"step":2}\n')
    records = JsonlRecords(stream)
    iterator = iter(records)
    assert next(iterator) == {"step": 1}
    assert stream.tell() == len(b'{"step":1}\n')
    assert list(iterator) == [{"step": 2}]
    assert records.warnings == 3


def test_import_recovers_after_committing_one_batch(repo, tmp_path, monkeypatch):
    path = _write(
        tmp_path / "retry.jsonl",
        [
            {"type": "PLANNER_RESPONSE", "input_tokens": n, "output_tokens": 2}
            for n in range(18)
        ],
    )
    write_turns = repo.write_turns

    def fail_after_commit(run_id, turns):
        write_turns(run_id, turns)
        raise OSError("synthetic interrupt")

    with monkeypatch.context() as patch:
        patch.setattr(repo, "write_turns", fail_after_commit)
        with pytest.raises(OSError, match="synthetic interrupt"):
            import_file(repo, path)

    assert _rows(repo, "SELECT completed_at FROM runs") == [(None,)]
    assert _rows(repo, "SELECT COUNT(*) FROM turns") == [(16,)]
    finished = import_file(repo, path)
    repeated = import_file(repo, path)
    assert repeated.already_imported and repeated.run_id == finished.run_id
    assert _rows(
        repo, "SELECT turn_index, input_tokens FROM turns ORDER BY turn_index"
    ) == [(n, n) for n in range(18)]
    assert _rows(repo, "SELECT COUNT(*) FROM sessions") == [(1,)]


def test_importers_group_kandev_transcripts_by_task_id(repo, tmp_path):
    from burndiff.analysis.quadratic import workflow_runs

    task = (
        "Kandev Task ID: task-1\n</kandev-system>\n[WORK — EXECUTE]\nЗаголовок задачи"
    )
    records = {
        Format.CODEX: [
            {
                "type": "response_item",
                "payload": {"type": "message", "role": "user", "content": task},
            }
        ],
        Format.ANTIGRAVITY: [{"type": "USER_INPUT", "text": task}],
        Format.CLAUDE: [
            {
                "type": "user",
                "sessionId": "claude-demo",
                "message": {"role": "user", "content": task},
            }
        ],
    }
    run_ids = []
    for source, prefix in records.items():
        fixture = FIXTURES / f"{source.value}_sample.jsonl"
        path = tmp_path / fixture.name
        path.write_text(
            "".join(json.dumps(record) + "\n" for record in prefix)
            + fixture.read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        run_ids.append(import_file(repo, path, source).run_id)
    [run] = workflow_runs(repo.conn)
    assert run.run_ids == tuple(run_ids)
    assert run.label == "Заголовок задачи"
    assert run.run_kind == "kandev"
    assert run.sources == ("antigravity", "claude", "codex")


@pytest.mark.parametrize("compact", [False, True])
def test_antigravity_compact_or_full_args_identity_and_tags(repo, tmp_path, compact):
    conversation = "6a831ec1-2db1-44a7-8788-9700f3ee6ccd"
    directory = tmp_path / "brain" / conversation / ".system_generated" / "logs"
    directory.mkdir(parents=True)
    name = "transcript.jsonl" if compact else "transcript_full.jsonl"

    def call(name, **args):
        return {
            "name": name,
            "args": {key: json.dumps(value) for key, value in args.items()}
            if compact
            else args,
        }

    path = _write(
        directory / name,
        [
            {"type": "SYSTEM_MESSAGE", "content": "system"},
            {
                "type": "USER_INPUT",
                "content": "<kandev-system>\nKandev Task ID: example-task\n"
                "Kandev Session ID: example-session\n</kandev-system>\n"
                "[WORK — DO THE TASK]\nИсходный заголовок",
            },
            {
                "type": "PLANNER_RESPONSE",
                "model": "gemini-4-neon-high",
                "tool_calls": [
                    call("read_file", Path="/data/a.py"),
                    call(
                        "run_command", CommandLine="nl -ba /data/b.py | sed -n '1,10p'"
                    ),
                    call("mcp_kandev_set_task_title_kandev", title="Улучшить трекинг"),
                ],
            },
            {"type": "ERROR_MESSAGE", "error": "diagnostic"},
            {"type": "GENERIC", "content": "first read"},
            {"type": "GENERIC", "content": "second read"},
        ],
    )
    with path.open("ab") as stream:
        stream.write(b'{"type":"PLANNER_RESPONSE","content":"unterminated"}')

    result = import_file(repo, path)
    assert result.warnings == 0
    assert _rows(repo, "SELECT source_session_id FROM sessions") == [(conversation,)]
    assert _rows(
        repo,
        "SELECT kind, tool_name, target_path FROM blocks WHERE target_path IS NOT NULL ORDER BY block_index",
    ) == [
        ("tool_call", "read_file", "/data/a.py"),
        ("tool_call", "run_command", "/data/b.py"),
        ("file_read", "read_file", "/data/a.py"),
        ("file_read", "run_command", "/data/b.py"),
    ]
    tags = {
        "kandev_task_id": "example-task",
        "kandev_session_id": "example-session",
        "stage": "work",
        "task_title": "Улучшить трекинг",
    }
    [(label, run_meta)] = _rows(repo, "SELECT label, meta_json FROM runs")
    assert label == "Улучшить трекинг"
    assert json.loads(run_meta)["tags"] == tags
    [(turn_meta,)] = _rows(repo, "SELECT meta_json FROM turns")
    assert json.loads(turn_meta)["tags"] == tags
    assert import_file(repo, path, tags={"stage": "review"}).tags_updated
    [(turn_meta,)] = _rows(repo, "SELECT meta_json FROM turns")
    assert json.loads(turn_meta)["tags"] == {**tags, "stage": "review"}
