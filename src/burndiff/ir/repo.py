"""Transactional writes to the canonical IR."""

import hashlib
import sqlite3
from collections.abc import Sequence
from contextlib import nullcontext

import zstandard

from .models import Session, Turn
from .scrub import content_text, scrub, scrub_text


def _text(value: str | None) -> str | None:
    return scrub_text(value) if value is not None else None


class Repository:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.compressor = zstandard.ZstdCompressor()

    def _transaction(self):
        return nullcontext() if self.conn.in_transaction else self.conn

    def upsert_run(
        self, source: str, source_key: str, label: str, *, meta: dict | None = None
    ) -> sqlite3.Row:
        with self._transaction():
            self.conn.execute(
                "INSERT INTO runs (source, source_key, label, meta_json) VALUES (?, ?, ?, ?) "
                "ON CONFLICT (source, source_key) DO NOTHING",
                (
                    scrub_text(source),
                    source_key,
                    scrub_text(label),
                    content_text(scrub(meta)) if meta is not None else None,
                ),
            )
            return self.conn.execute(
                "SELECT * FROM runs WHERE source = ? AND source_key = ?",
                (scrub_text(source), source_key),
            ).fetchone()

    def upgrade_run_label(self, run_id: int, label: str, priority: int) -> None:
        with self._transaction():
            self.conn.execute(
                """
                UPDATE runs SET label = ?,
                    meta_json = json_set(COALESCE(meta_json, '{}'), '$.label_priority', ?)
                WHERE id = ? AND (
                    COALESCE(json_extract(meta_json, '$.label_priority'), 0) < ?
                    OR (json_extract(meta_json, '$.label_priority') = ? AND label != ?)
                )
                """,
                (
                    scrub_text(label),
                    priority,
                    run_id,
                    priority,
                    priority,
                    scrub_text(label),
                ),
            )

    def upsert_session(self, run_id: int, session: Session) -> int:
        source_id = scrub_text(session.source_session_id)
        # Keep distinct opaque identities even when their display values redact identically.
        if source_id != session.source_session_id:
            source_id += (
                ":"
                + hashlib.sha256(
                    session.source_session_id.encode("utf-8", errors="replace")
                ).hexdigest()
            )
        self.conn.execute(
            "INSERT INTO sessions (run_id, source_session_id, is_sidechain, started_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT (run_id, source_session_id, is_sidechain) DO NOTHING",
            (run_id, source_id, session.is_sidechain, _text(session.started_at)),
        )
        return self.conn.execute(
            "SELECT id FROM sessions WHERE run_id = ? AND source_session_id = ? AND is_sidechain = ?",
            (run_id, source_id, session.is_sidechain),
        ).fetchone()[0]

    def _blob(self, digest: str, payload: bytes, size: int) -> int:
        self.conn.execute(
            "INSERT INTO blobs (sha256, zstd_payload, uncompressed_bytes) VALUES (?, ?, ?) "
            "ON CONFLICT (sha256) DO NOTHING",
            (digest, payload, size),
        )
        return self.conn.execute(
            "SELECT id FROM blobs WHERE sha256 = ?", (digest,)
        ).fetchone()[0]

    def store_blob(self, content: object) -> int:
        text = content_text(scrub(content))
        data = text.encode("utf-8")
        digest = hashlib.sha256(data).hexdigest()
        compressed = self.compressor.compress(data)
        with self._transaction():
            return self._blob(digest, compressed, len(data))

    def read_blob(self, blob_id: int) -> bytes:
        payload = self.conn.execute(
            "SELECT zstd_payload FROM blobs WHERE id = ?", (blob_id,)
        ).fetchone()[0]
        return zstandard.ZstdDecompressor().decompress(payload)

    def write_turns(self, run_id: int, turns: Sequence[Turn]) -> None:
        # Prepare redacted, compressed payloads before taking the SQLite writer lock.
        rows = []
        for turn in turns:
            blocks = []
            for block in turn.blocks:
                text = content_text(scrub(block.content))
                data = text.encode("utf-8")
                digest = hashlib.sha256(data).hexdigest()
                args_hash = None
                if block.args is not None:
                    args = content_text(scrub(block.args)).encode("utf-8")
                    args_hash = hashlib.sha256(args).hexdigest()
                blocks.append(
                    (
                        block,
                        digest,
                        text[:200],
                        self.compressor.compress(data),
                        len(data),
                        args_hash,
                    )
                )
            rows.append((turn, blocks))

        with self._transaction():
            session_ids = {}
            for turn, blocks in rows:
                if turn.session not in session_ids:
                    session_ids[turn.session] = self.upsert_session(
                        run_id, turn.session
                    )
                session_id = session_ids[turn.session]
                turn_id = self._insert_turn(session_id, turn)
                if turn_id is None:
                    continue
                self.conn.executemany(
                    """
                    INSERT INTO blocks (
                        turn_id, block_index, kind, role, content_hash, first_seen_turn,
                        last_seen_turn, target_path, tool_name, args_hash, is_error,
                        preview_200c, blob_id, token_count
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        (
                            turn_id,
                            index,
                            scrub_text(block.kind),
                            _text(block.role),
                            digest,
                            turn.turn_index,
                            turn.turn_index,
                            _text(block.target_path),
                            _text(block.tool_name),
                            args_hash,
                            block.is_error,
                            preview,
                            self._blob(digest, payload, size),
                            block.token_count,
                        )
                        for index, (
                            block,
                            digest,
                            preview,
                            payload,
                            size,
                            args_hash,
                        ) in enumerate(blocks)
                    ),
                )

    def _insert_turn(
        self, session_id: int, turn: Turn, *, turn_id: int | None = None
    ) -> int | None:
        usage = turn.usage
        if usage is None:
            raise ValueError("A persisted model call must have normalized usage")
        row = self.conn.execute(
            """
            INSERT INTO turns (
                id, session_id, turn_index, source_turn_id, timestamp, provider, model,
                input_tokens, output_tokens, cached_read_tokens, cache_write_tokens,
                usage_source, is_compaction, req_blob_id, meta_json, cost_usd,
                cache_bust_confirmed, cache_bust_reason, cache_bust_jsonpath,
                cache_bust_diff, cache_bust_wasted_tokens, cache_bust_cost_usd
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (session_id, turn_index) DO NOTHING RETURNING id
            """,
            (
                turn_id,
                session_id,
                turn.turn_index,
                _text(turn.source_turn_id),
                _text(turn.timestamp),
                scrub_text(turn.provider),
                _text(turn.model),
                usage.input_tokens,
                usage.output_tokens,
                usage.cached_read_tokens,
                usage.cache_write_tokens,
                usage.source,
                turn.is_compaction,
                turn.req_blob_id,
                content_text(scrub(turn.meta)) if turn.meta is not None else None,
                turn.cost_usd,
                turn.cache_bust_confirmed,
                _text(turn.cache_bust_reason),
                _text(turn.cache_bust_jsonpath),
                _text(turn.cache_bust_diff),
                turn.cache_bust_wasted_tokens,
                turn.cache_bust_cost_usd,
            ),
        ).fetchone()
        return row[0] if row is not None else None

    def complete_run(self, run_id: int, warning_count: int) -> None:
        with self._transaction():
            self.conn.execute(
                "UPDATE runs SET completed_at = CURRENT_TIMESTAMP, warning_count = ? "
                "WHERE id = ? AND completed_at IS NULL",
                (warning_count, run_id),
            )
