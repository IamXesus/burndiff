"""Selected request metadata, without response bodies or transcript previews."""

import re
from bisect import bisect_left, bisect_right
from collections import Counter

from burndiff.analysis.cache_diff import MESSAGE_KEYS
from burndiff.analysis.problems import CACHE_REASONS, SAFE_TOOLS
from burndiff.analysis.quadratic import (
    TOOL_OUTPUTS,
    BlockBurn,
    _archived,
    _archived_lifetimes,
)
from burndiff.ir.repo import Repository

from .trace import context_category


def _blocks(conn, turns, boundaries, selected):
    if not turns:
        return
    by_index = {turn["turn_index"]: turn for turn in turns}
    positions = Counter()
    if turns[0]["source"] in ("demo", "proxy"):
        for block in _archived_lifetimes(
            Repository(conn), turns, boundaries, use_prefix=True
        ):
            first = block.first_seen_turn
            if first > selected:
                break
            position = positions[first]
            positions[first] += 1
            yield block, position, block.direct_tokens
        return
    rows = conn.execute(
        """SELECT t.turn_index, b.kind, b.role, b.target_path, b.tool_name, b.is_error,
                  b.token_count, CASE WHEN b.kind = 'msg' THEN substr(ltrim(b.preview_200c), 1, 48) ELSE '' END AS header
           FROM turns t JOIN blocks b ON b.turn_id = t.id
           WHERE t.session_id = ? AND t.turn_index BETWEEN ? AND ? ORDER BY t.turn_index, b.block_index""",
        (turns[0]["session_id"], turns[0]["turn_index"], selected),
    )
    indices = list(by_index)
    for row in rows:
        first = row["turn_index"]
        if first not in by_index:
            continue
        position = positions[first]
        positions[first] += 1
        if row["kind"] in ("request", "response"):
            continue
        boundary = bisect_right(boundaries, first)
        last = (
            indices[bisect_left(indices, boundaries[boundary]) - 1]
            if boundary < len(boundaries)
            else indices[-1]
        )
        block = BlockBurn(
            turns[0]["session_id"],
            by_index[first]["stage"],
            row["kind"],
            row["role"],
            row["header"],
            row["target_path"],
            row["tool_name"],
            is_error=bool(row["is_error"]),
            first_seen_turn=first,
            last_seen_turn=last,
        )
        yield block, position, row["token_count"]


def _usage(turn, field):
    if not turn or turn["usage_source"] == "truncated":
        return None
    if field != "input_tokens" and turn["usage_source"] != "provider":
        return None
    return turn[field]


def _source(turn):
    if _archived(turn) and turn["provider"] in MESSAGE_KEYS:
        return "archive"
    return "unavailable" if turn["source"] in ("demo", "proxy") else "reconstruction"


def _changed_section(conn, turn_id):
    path = conn.execute(
        "SELECT cache_bust_jsonpath FROM turns WHERE id = ?", (turn_id,)
    ).fetchone()[0]
    root = re.split(r"[.\[]", (path or "").removeprefix("$."), maxsplit=1)[0]
    return (
        root
        if root
        in {
            "tools",
            "messages",
            "input",
            "contents",
            "system",
            "instructions",
            "systemInstruction",
            "cache_control",
            "cachedContent",
        }
        else None
    )


def turn_context(conn, turns, selected, copies):
    indices = [turn["turn_index"] for turn in turns]
    positions = {index: position for position, index in enumerate(indices)}
    index = selected["turn_index"]
    current = positions[index]
    previous = turns[current - 1] if current else None
    boundaries = [
        turn["turn_index"]
        for turn in turns
        if turn["is_compaction"]
        or (turn["id"] in copies and copies[turn["id"]]["is_compaction"])
    ]
    start = max(
        (positions[item] for item in boundaries if positions[item] < current), default=0
    )
    stop = next(
        (positions[item] for item in boundaries if positions[item] > current),
        len(turns),
    )
    blocks = []
    window = turns[start:stop] if _source(selected) != "unavailable" else []
    for block, position, size in _blocks(conn, window, boundaries, index):
        first, last = block.first_seen_turn, block.last_seen_turn
        if positions[last] < current - 1:
            continue
        origin = turns[positions[first]]
        tool = (block.tool_name or "").rsplit(":", 1)[-1]
        blocks.append(
            {
                "category": context_category(block),
                "tool": tool if tool in SAFE_TOOLS else None,
                "target": f"op:{origin['id']}:{position}",
                "first": first + 1,
                "last": last + 1,
                "change": "removed"
                if last < index
                else "added"
                if first == index
                else "retained",
                "direct_tokens": size,
                "repeat_tokens": size * (positions[last] - positions[first])
                if size is not None
                else None,
                "can_cap": block.kind in TOOL_OUTPUTS
                and not block.is_error
                and size is not None,
            }
        )

    def reference(turn):
        return {
            "id": turn["id"],
            "number": turn["turn_index"] + 1,
            "input_tokens": _usage(turn, "input_tokens"),
            "source": _source(turn),
            "usage_source": turn["usage_source"],
        }

    reason = selected["cache_bust_reason"]
    confirmed = bool(selected["cache_bust_confirmed"])
    return {
        **reference(selected),
        "previous": reference(previous) if previous else None,
        "compactions": [
            reference(turns[positions[boundary]]) for boundary in boundaries
        ],
        "cache": {
            "read": _usage(selected, "cached_read_tokens"),
            "write": _usage(selected, "cache_write_tokens"),
            "previous_read": _usage(previous, "cached_read_tokens"),
            "previous_write": _usage(previous, "cache_write_tokens"),
            "confirmed": confirmed,
            "section": _changed_section(conn, selected["id"]),
            "lost": selected["cache_bust_wasted_tokens"] if confirmed else None,
            "reason": reason
            if reason
            in CACHE_REASONS | {"prefix_drift_unconfirmed", "prefix_unavailable"}
            else None,
        },
        "blocks": blocks,
    }
