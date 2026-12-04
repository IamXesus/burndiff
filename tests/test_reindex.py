import json
from contextlib import closing

from typer.testing import CliRunner

from burndiff.cli import app
from burndiff.ir import reindex as migration
from burndiff.ir.classify import explicit_run_key
from burndiff.ir.db import connect
from burndiff.ir.models import Block, Session, Turn, Usage
from burndiff.ir.repo import Repository
from burndiff.proxy.capture import REQUEST_LIMIT, BoundedBytes, ResponseCapture
from burndiff.proxy.ingest import ingest
from burndiff.proxy.tagger import DEFAULT_TAGS


def _request(length):
    return {
        "model": "gpt-6.2-sol",
        "prompt_cache_key": "cache-key",
        "input": [
            {
                "role": "user",
                "content": "Kandev Task ID: task-1\nKandev Session ID: session-1\n"
                "<!-- /workflow-instructions -->\n[WORK — EXECUTE]\nImplement the plan",
            },
            *({"role": "assistant", "content": f"item {i}"} for i in range(length - 1)),
        ],
    }


def _legacy_archive(path):
    with closing(connect(path)) as conn:
        repo = Repository(conn)
        run_id = repo.upsert_run("proxy", explicit_run_key(DEFAULT_TAGS), "default")[
            "id"
        ]
        for index, length in enumerate((12, 3)):
            repo.write_turns(
                run_id,
                [
                    Turn(
                        Session(f"legacy-{index}"),
                        0,
                        "openai_responses",
                        source_turn_id=f"resp_legacy_{index}",
                        model="gpt-6.2-sol",
                        usage=Usage(4000, 100, 2048 if index == 0 else 0),
                        req_blob_id=repo.store_blob(_request(length)),
                        blocks=[Block("request", {"index": index})],
                        meta={"tags": DEFAULT_TAGS},
                    )
                ],
            )
        repo.write_turns(
            run_id, [Turn(Session("no-archive"), 0, "openai_responses", usage=Usage())]
        )
        repo.upsert_run("proxy", "empty", "Empty capture")


def _archive_rows(path):
    with closing(connect(path, read_only=True)) as conn:
        turns = conn.execute("SELECT id, req_blob_id FROM turns ORDER BY id").fetchall()
        blocks = conn.execute(
            "SELECT id, turn_id, blob_id FROM blocks ORDER BY id"
        ).fetchall()
        blobs = conn.execute("SELECT id, sha256 FROM blobs ORDER BY id").fetchall()
        return tuple([tuple(row) for row in rows] for rows in (turns, blocks, blobs))


def _dump(path):
    with closing(connect(path, read_only=True)) as conn:
        return list(conn.iterdump())


def test_reindex_cli_preview_relinks_legacy_turns_without_recreating_them(tmp_path):
    db = tmp_path / "takes.db"
    _legacy_archive(db)
    original_dump = _dump(db)
    original_archive = _archive_rows(db)
    runner = CliRunner()

    preview = runner.invoke(app, ["reindex", "--db", str(db), "--dry-run"])
    assert preview.exit_code == 0, preview.exception
    assert "3 scanned, 2 would change" in preview.stdout
    assert _dump(db) == original_dump

    apply = runner.invoke(app, ["reindex", "--db", str(db)])
    assert apply.exit_code == 0, apply.exception
    assert "3 scanned, 2 changed" in apply.stdout
    assert "Removed 2 empty sessions and 1 empty runs" in apply.stdout
    assert _archive_rows(db) == original_archive
    with closing(connect(db, read_only=True)) as conn:
        rows = conn.execute(
            """
            SELECT r.source_key, s.source_session_id, t.turn_index, t.is_compaction,
                   t.cache_bust_reason, b.first_seen_turn, b.last_seen_turn
            FROM turns t JOIN sessions s ON s.id = t.session_id JOIN runs r ON r.id = s.run_id
            LEFT JOIN blocks b ON b.turn_id = t.id ORDER BY t.id
            """
        ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("kandev:task-1", "pck:cache-key", 0, 0, None, 0, 0),
        ("kandev:task-1", "pck:cache-key", 1, 1, "compaction", 1, 1),
        (explicit_run_key(DEFAULT_TAGS), "no-archive", 0, 0, None, None, None),
    ]

    applied_dump = _dump(db)
    assert migration.reindex(db).changed == 0
    assert _dump(db) == applied_dump


def test_reindex_reads_concurrent_proxy_tail_outside_writer_lock(tmp_path, monkeypatch):
    db = tmp_path / "concurrent.db"
    _legacy_archive(db)
    original = migration._request
    inserted = False

    def request_while_proxy_writes(repo, blob_id):
        nonlocal inserted
        if not inserted:
            inserted = True
            body = BoundedBytes(REQUEST_LIMIT)
            body.add(json.dumps(_request(4)).encode())
            capture = ResponseCapture("openai_responses", "", False)
            capture.feed(
                b'{"id":"resp_live","usage":{"input_tokens":4000,"output_tokens":100}}'
            )
            from datetime import UTC, datetime

            # Uses a separate connection and the same writer path as the HTTP proxy.
            ingest(
                db,
                "openai_responses",
                None,
                datetime.now(UTC),
                DEFAULT_TAGS,
                200,
                body,
                "",
                capture,
                (),
                set(),
                None,
            )
        return original(repo, blob_id)

    monkeypatch.setattr(migration, "_request", request_while_proxy_writes)
    result = migration.reindex(db)
    assert (result.scanned, result.tail) == (4, 1)
    with closing(connect(db, read_only=True)) as conn:
        rows = conn.execute(
            """
            SELECT t.source_turn_id, t.turn_index, json_extract(t.meta_json, '$.previous_turn_id')
            FROM turns t JOIN sessions s ON s.id = t.session_id JOIN runs r ON r.id = s.run_id
            WHERE r.source_key = 'kandev:task-1' ORDER BY t.turn_index
            """
        ).fetchall()
    assert [tuple(row) for row in rows] == [
        ("resp_legacy_0", 0, None),
        ("resp_legacy_1", 1, 1),
        ("resp_live", 2, 2),
    ]
    assert migration.reindex(db).changed == 0
