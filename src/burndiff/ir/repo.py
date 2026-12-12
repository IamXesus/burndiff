"""Transactional writes to the canonical IR."""

import hashlib
import json
import sqlite3
from collections.abc import Sequence
from contextlib import nullcontext

import zstandard

from burndiff.analysis.cache_diff import PreviousCall, analyze_cache
from burndiff.analysis.pricing import PricingCatalog, cost_usd, load_pricing

from . import packing
from .classify import digest
from .models import Session, Turn, Usage
from .scrub import content_text, scrub, scrub_text
from .tokens import count_tokens
from .watch_batch import WatchAck, WatchBatch


def _text(value: str | None) -> str | None:
    return scrub_text(value) if value is not None else None


def _identity_key(value: str) -> str:
    cleaned = scrub_text(value)
    if cleaned != value:
        # Distinguish opaque identities even when their display values redact alike.
        cleaned += (
            ":" + hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()
        )
    return cleaned


def is_expanded_call(row: sqlite3.Row) -> bool:
    columns = row.keys()
    return (
        row["kind"] == "tool_call"
        and row["token_count"] is not None
        and ("token_count_estimated" not in columns or not row["token_count_estimated"])
    )


class Repository:
    def __init__(self, conn: sqlite3.Connection, *, mode: str = "full", refs=None):
        self.conn = conn
        self.mode = mode
        self.refs = refs or {}
        self.compressor = zstandard.ZstdCompressor()
        self.decompressor = zstandard.ZstdDecompressor()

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
        source_id = _identity_key(session.source_session_id)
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
        standalone = not self.conn.in_transaction
        with self._transaction():
            if packing.enabled(self.conn) and (
                len(data) > 1024 or packing.IMAGE.search(data)
            ):
                if not self.conn.in_transaction:
                    self.conn.execute("BEGIN IMMEDIATE")
                compressed = packing.pack(self.conn, data, self.compressor)
            else:
                compressed = self.compressor.compress(data)
            key = self._blob(digest, compressed, len(data))
            if standalone:
                self.conn.execute("""CREATE TABLE IF NOT EXISTS pending_requests(
                    blob INTEGER PRIMARY KEY REFERENCES blobs(id) ON DELETE CASCADE,
                    expires INTEGER)""")
                self.conn.execute(
                    "INSERT OR REPLACE INTO pending_requests VALUES(?,unixepoch()+3600)",
                    (key,),
                )
            return key

    def read_blob(self, blob_id: int) -> bytes:
        payload, expected = self.conn.execute(
            "SELECT zstd_payload,sha256 FROM blobs WHERE id = ?", (blob_id,)
        ).fetchone()
        if payload.startswith(packing.MAGIC):
            return packing.unpack(self.conn, payload, expected)
        return self.decompressor.decompress(payload)

    def write_turns(self, run_id: int, turns: Sequence[Turn]) -> None:
        # Prepare redacted, compressed payloads before taking the SQLite writer lock.
        rows = [(turn, self._prepare_blocks(turn)) for turn in turns]
        self._write_prepared_turns(run_id, rows)

    def _write_prepared_turns(
        self, run_id: int, rows: Sequence[tuple[Turn, list[tuple]]]
    ) -> None:
        with self._transaction():
            session_ids = {}
            for turn, blocks in rows:
                if turn.session not in session_ids:
                    session_ids[turn.session] = self.upsert_session(
                        run_id, turn.session
                    )
                session_id = session_ids[turn.session]
                if (turn_id := self._insert_turn(session_id, turn)) is not None:
                    self._write_blocks(turn_id, turn.turn_index, blocks)
                    if (
                        turn.req_blob_id
                        and self.conn.execute(
                            "SELECT 1 FROM sqlite_master WHERE name='pending_requests'"
                        ).fetchone()
                    ):
                        self.conn.execute(
                            "DELETE FROM pending_requests WHERE blob=?",
                            (turn.req_blob_id,),
                        )

    def _prepare_blocks(self, turn: Turn) -> list[tuple]:
        rows = []
        for index, block in enumerate(turn.blocks):
            text = content_text(scrub(block.content))
            estimated = block.token_count is None
            tokens = (
                (count_tokens(text) if text else 0) if estimated else block.token_count
            )
            data = text.encode("utf-8")
            content_hash = hashlib.sha256(data).hexdigest()
            payload = None
            if self.mode == "full" and content_hash not in self.refs:
                if (
                    block.kind == "request"
                    and len(data) > 1024
                    or packing.IMAGE.search(data)
                ) and packing.enabled(self.conn):
                    payload = packing.RawPart(data)
                else:
                    payload = self.compressor.compress(data)
            args_hash = None
            if block.args is not None:
                args = content_text(scrub(block.args)).encode("utf-8")
                args_hash = hashlib.sha256(args).hexdigest()
            rows.append(
                (
                    index,
                    scrub_text(block.kind),
                    _text(block.role),
                    content_hash,
                    _text(block.target_path) if self.mode != "light" else None,
                    _text(block.tool_name),
                    args_hash,
                    block.is_error,
                    text[:200] if self.mode != "light" else "",
                    payload,
                    len(data),
                    tokens,
                    estimated,
                )
            )
        return rows

    def _write_blocks(self, turn_id: int, turn_index: int, rows: list[tuple]) -> None:
        def persist(digest, payload, size):
            if payload is None:
                return None
            if isinstance(payload, packing.RawPart):
                payload = packing.pack(
                    self.conn, payload.data, self.compressor, whole=True
                )
            return self._blob(digest, payload, size)

        self.conn.executemany(
            """
            INSERT INTO blocks (
                turn_id, block_index, kind, role, content_hash, first_seen_turn,
                last_seen_turn, target_path, tool_name, args_hash, is_error,
                preview_200c, blob_id, token_count, token_count_estimated
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                (
                    turn_id,
                    index,
                    kind,
                    role,
                    digest,
                    turn_index,
                    turn_index,
                    path,
                    tool,
                    args_hash,
                    error,
                    preview,
                    persist(digest, payload, size),
                    count,
                    estimated,
                )
                for index, kind, role, digest, path, tool, args_hash, error, preview, payload, size, count, estimated in rows
            ),
        )

    def upsert_watch_batch(self, batch: WatchBatch) -> WatchAck:
        session = Session(
            batch.session.source_session_id,
            batch.session.is_sidechain,
            batch.session.started_at,
        )
        turns = [item.to_turn(session) for item in batch.turns]
        prepared = [self._prepare_blocks(turn) for turn in turns]
        catalog = load_pricing()
        run_meta = scrub(batch.run_meta)
        priority = run_meta.pop("label_priority", 0)
        run_meta["live"] = True
        if task_id := run_meta.get("kandev_task_id") or run_meta.get("tags", {}).get(
            "kandev_task_id"
        ):
            run_meta.update(kandev_task_id=task_id, run_kind="kandev")

        with self.conn:
            self.conn.execute("BEGIN IMMEDIATE")
            # Keep live batches outside the static import's fingerprint namespace.
            run = self.upsert_run(batch.source, "watch:" + digest(batch.source_key), batch.label)
            run_id = run["id"]
            existing_meta = json.loads(run["meta_json"] or "{}")
            if priority >= existing_meta.get("label_priority", 0):
                self.upgrade_run_label(run_id, batch.label, priority)
            elif "tags" in run_meta:
                run_meta["tags"].pop("task_title", None)
            self.conn.execute(
                """
                UPDATE runs SET completed_at = CURRENT_TIMESTAMP,
                    meta_json = json_patch(COALESCE(meta_json, '{}'), ?)
                WHERE id = ?
                """,
                (content_text(run_meta), run_id),
            )
            session_id = self.upsert_session(run_id, session)
            if batch.session.meta:
                self.conn.execute(
                    "UPDATE sessions SET meta_json = json_patch(COALESCE(meta_json, '{}'), ?) "
                    "WHERE id = ?",
                    (content_text(scrub(batch.session.meta)), session_id),
                )
            accepted = sum(
                self._upsert_watch_turn(session_id, turn, blocks, catalog)
                for turn, blocks in zip(turns, prepared)
            )
            last = self.conn.execute(
                """
                SELECT t.turn_index, (SELECT count(*) FROM blocks WHERE turn_id = t.id)
                FROM turns AS t WHERE t.session_id = ? ORDER BY t.turn_index DESC LIMIT 1
                """,
                (session_id,),
            ).fetchone()
        return {
            "run_id": run_id,
            "accepted_turns": accepted,
            "max_turn_index": last[0],
            "last_turn_blocks": last[1],
        }

    def _upsert_watch_turn(
        self, session_id: int, turn: Turn, blocks: list[tuple], catalog: PricingCatalog
    ) -> bool:
        existing = self.conn.execute(
            """
            SELECT t.id, (SELECT count(*) FROM blocks WHERE turn_id = t.id)
            FROM turns AS t WHERE t.session_id = ? AND t.turn_index = ?
            """,
            (session_id, turn.turn_index),
        ).fetchone()
        if existing and len(blocks) <= existing[1]:
            return False

        previous = self.conn.execute(
            """
            SELECT input_tokens, output_tokens, cached_read_tokens, cache_write_tokens,
                   usage_source, timestamp, is_compaction
            FROM turns WHERE session_id = ? AND turn_index < ? ORDER BY turn_index DESC LIMIT 1
            """,
            (session_id, turn.turn_index),
        ).fetchone()
        usage = turn.usage
        assert usage is not None
        turn.cost_usd = cost_usd(
            turn.model,
            usage,
            (turn.meta or {}).get("cache_write_1h_tokens", 0),
            catalog,
        )
        if previous:
            analyze_cache(
                turn,
                PreviousCall(
                    Usage(*previous[:5]),
                    previous["timestamp"],
                    is_compaction=bool(previous["is_compaction"]),
                ),
                catalog=catalog,
            )
        if existing is None:
            turn_id = self._insert_turn(session_id, turn)
        else:
            turn_id = existing[0]
            self.conn.execute(
                """
                UPDATE turns SET input_tokens = ?, output_tokens = ?,
                    cached_read_tokens = ?, cache_write_tokens = ?, usage_source = ?,
                    meta_json = COALESCE(?, meta_json), is_compaction = ?, cost_usd = ?,
                    cache_bust_confirmed = ?, cache_bust_reason = ?, cache_bust_wasted_tokens = ?,
                    cache_bust_cost_usd = ? WHERE id = ?
                """,
                (
                    usage.input_tokens,
                    usage.output_tokens,
                    usage.cached_read_tokens,
                    usage.cache_write_tokens,
                    usage.source,
                    content_text(scrub(turn.meta)) if turn.meta is not None else None,
                    turn.is_compaction,
                    turn.cost_usd,
                    turn.cache_bust_confirmed,
                    turn.cache_bust_reason,
                    turn.cache_bust_wasted_tokens,
                    turn.cache_bust_cost_usd,
                    turn_id,
                ),
            )
            self.conn.execute("DELETE FROM blocks WHERE turn_id = ?", (turn_id,))
        self._write_blocks(turn_id, turn.turn_index, blocks)
        if self.refs:
            from .local_refs import attach
            for key,hash_value in self.conn.execute('SELECT id,content_hash FROM blocks WHERE turn_id=?',(turn_id,)):
                if hash_value in self.refs: attach(self.conn,key,self.refs[hash_value])
        return True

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
