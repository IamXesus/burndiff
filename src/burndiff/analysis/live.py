"""Bounded diagnostics for the most recently appended session of one run."""

import hashlib
import posixpath
import sqlite3
from collections import Counter
from contextlib import closing
from pathlib import Path

from burndiff.ir.db import connect

WINDOW = 16
BLOCK_LIMIT = 64


def _events(conn: sqlite3.Connection, turn_id: int) -> tuple:
    blocks = conn.execute(
        """SELECT kind, target_path, tool_name, args_hash, is_error FROM blocks
           WHERE turn_id=? ORDER BY block_index DESC LIMIT ?""",
        (turn_id, BLOCK_LIMIT),
    ).fetchall()
    events = []
    for kind, path, tool, args, failed in reversed(blocks):
        if kind == "file_read" and path and not failed:
            key = posixpath.normpath(path.replace("\\", "/"))
            events.append(("read", hashlib.sha256(key.encode()).digest()))
        elif kind == "tool_call":
            key = (tool, args) if tool and (args or failed) else None
            events.append(
                ("call", hashlib.sha256(repr(key).encode()).digest() if key else None)
            )
    return tuple(events)


class LiveWindow:
    def __init__(self):
        self.events = {}


def snapshot(
    db: Path,
    run_id: int,
    scope: str = "",
    cursor: str = "",
    *,
    window: LiveWindow | None = None,
    metrics_only: bool = False,
) -> dict:
    with closing(connect(db, read_only=True)) as conn:
        conn.execute("BEGIN")
        run = conn.execute(
            "SELECT source, source_key, created_at FROM runs WHERE id=?", (run_id,)
        ).fetchone()
        if not run:
            raise LookupError
        identity = hashlib.sha256(repr((run_id, *run)).encode()).hexdigest()
        if scope and scope != identity:
            raise LookupError
        turns = conn.execute(
            """SELECT id, turn_index, input_tokens, output_tokens, cached_read_tokens,
                      usage_source, cache_bust_confirmed, cache_bust_wasted_tokens,
                      is_compaction, (SELECT block_index FROM blocks WHERE turn_id=t.id
                                      ORDER BY block_index DESC LIMIT 1) AS last_block
               FROM turns t WHERE session_id=(
                   SELECT s.id FROM sessions s WHERE run_id=? ORDER BY
                   (SELECT id FROM turns WHERE session_id=s.id ORDER BY turn_index DESC LIMIT 1)
                   DESC LIMIT 1)
               ORDER BY turn_index DESC LIMIT ?""",
            (run_id, WINDOW),
        ).fetchall()[::-1]
        revision = hashlib.sha256(repr(list(map(tuple, turns))).encode()).hexdigest()
        if revision == cursor and scope == identity:
            return {}
        warnings = {}
        reads = Counter()
        previous = None
        streak = 0
        partial = False
        cached = window.events if window else {}
        updated = {}
        for turn in turns if not metrics_only else ():
            index = turn["turn_index"]
            truncated = (turn["last_block"] or 0) >= BLOCK_LIMIT
            partial |= truncated
            if truncated or turn["is_compaction"]:
                previous = None
                reads.clear()
                warnings.clear()
            if turn["cache_bust_confirmed"] and turn["usage_source"] == "provider":
                lost = turn["cache_bust_wasted_tokens"]
                if lost and lost > 0:
                    warnings["cache"] = {"turn": index, "lost": lost}
            if turn["last_block"] is None:
                continue
            fingerprint = (identity, turn["id"], turn["last_block"])
            updated[fingerprint] = (
                cached[fingerprint]
                if fingerprint in cached
                else _events(conn, turn["id"])
            )
            for kind, key in updated[fingerprint]:
                if kind == "read":
                    reads[key] += 1
                    if reads[key] >= 2:
                        warnings["read"] = {"turn": index, "count": reads[key]}
                else:
                    streak = streak + 1 if key and key == previous else 1
                    previous = key
                    if streak >= 3:
                        warnings["retry"] = {"turn": index, "count": streak}
        if window:
            window.events = updated
        measured = [row for row in turns if row["usage_source"] == "provider"]
        return {
            "scope": identity,
            "cursor": revision,
            "burn": {
                "turns": len(turns),
                "input": sum(row["input_tokens"] for row in turns),
                "output": sum(row["output_tokens"] for row in turns),
                "provider_turns": len(measured),
            },
            "hotspots": sorted(
                (
                    {
                        "turn": row["turn_index"],
                        "tokens": row["input_tokens"] + row["output_tokens"],
                    }
                    for row in turns
                ),
                key=lambda item: -item["tokens"],
            )[:5],
            "cache": {
                "provider_turns": len(measured),
                "cached_tokens": sum(row["cached_read_tokens"] for row in measured)
                if measured
                else None,
                "drops": sum(row["cache_bust_confirmed"] for row in measured)
                if measured
                else None,
            },
            "partial": partial,
            "warnings": warnings,
        }
