import sqlite3
from contextlib import closing

import pytest
import zstandard

from burndiff.ir import tokens
from burndiff.ir.db import connect
from burndiff.ir.models import Block, Session, Turn, Usage
from burndiff.ir.repo import Repository


def test_sqlite_schema_journaling_and_constraints(tmp_path):
    with closing(connect(tmp_path / "nested" / "ir.db")) as conn:
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        assert conn.execute("PRAGMA foreign_keys").fetchone()[0] == 1
        assert conn.execute("PRAGMA busy_timeout").fetchone()[0] == 5000
        assert {
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        } == {
            "runs", "sessions", "turns", "blocks", "blobs",
            "workflow_summaries", "workflow_rollups", "workflow_run_members",
            "dirty_runs", "read_model_meta", "workflow_filtered_waste",
            "outcome_snapshots", "tool_profiles",
        }

        repo = Repository(conn)
        run_id = repo.upsert_run("demo", "demo-key", "example.jsonl")["id"]
        with pytest.raises(sqlite3.IntegrityError, match="CHECK"):
            repo.write_turns(
                run_id,
                [
                    Turn(Session(), 0, "demo", usage=Usage(100, 1, 70, 30)),
                    Turn(Session(), 1, "demo", usage=Usage(100, 1, 100, 1)),
                ],
            )
        assert conn.execute("SELECT COUNT(*) FROM turns").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM sessions").fetchone()[0] == 0
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
            repo.write_turns(run_id + 1, [Turn(Session(), 0, "demo", usage=Usage())])


def test_repository_redacts_before_preview_hash_blob_and_diff(tmp_path):
    with closing(connect(tmp_path / "ir.db")) as conn:
        repo = Repository(conn)
        first = repo.store_blob("Authorization: synthetic-private-value")
        second = repo.store_blob("Authorization: second-private-value")
        assert first == second

        run_id = repo.upsert_run("demo", "demo-key", "example.jsonl")["id"]
        repo.write_turns(
            run_id,
            [
                Turn(
                    Session("session"),
                    3,
                    "demo",
                    usage=Usage(100, 10, 70, 30),
                    cache_bust_diff='- "Authorization": "Basic synthetic-secret"',
                    meta={"headers": {"Cookie": "sample=synthetic"}},
                    blocks=[
                        Block("msg", "x" * 195 + " sk-synthetic-only suffix", "user")
                    ],
                    req_blob_id=first,
                )
            ],
        )

        turn = conn.execute("SELECT * FROM turns").fetchone()
        assert turn["req_blob_id"] == first
        assert turn["cache_bust_diff"] == '- "Authorization": "[REDACTED]"'
        assert turn["meta_json"] == '{"headers":{"Cookie":"[REDACTED]"}}'
        block = conn.execute("SELECT * FROM blocks").fetchone()
        assert block["preview_200c"] == "x" * 195 + " [RED"
        assert (block["first_seen_turn"], block["last_seen_turn"]) == (3, 3)
        contents = [
            zstandard.decompress(row[0]).decode()
            for row in conn.execute("SELECT zstd_payload FROM blobs ORDER BY id")
        ]
        assert contents == [
            "Authorization: [REDACTED]",
            "x" * 195 + " [REDACTED] suffix",
        ]


def test_token_estimation_uses_deterministic_fallback_without_cache(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("TIKTOKEN_CACHE_DIR", str(tmp_path))
    tokens._encoding.cache_clear()

    def unexpected_download(*args):
        pytest.fail("Tokenizer must be local during import")

    monkeypatch.setattr(tokens.tiktoken, "get_encoding", unexpected_download)
    try:
        assert [tokens.count_tokens(text) for text in ("", "abc", "abcdefghijkl")] == [
            1,
            1,
            3,
        ]
    finally:
        tokens._encoding.cache_clear()
