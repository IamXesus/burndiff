"""Merge paired operations in the order used for Waterfall links."""

from collections import defaultdict, deque

from burndiff.ir.repo import is_expanded_call


def _block_key(block: dict) -> tuple:
    return tuple(
        block[key]
        for key in (
            "kind",
            "role",
            "tool_name",
            "target_path",
            "content_hash",
            "args_hash",
        )
    )


def stored_blocks(
    conn, turn_ids: list[int], *, limit=-1, offset=0
) -> dict[int, list[dict]]:
    if not turn_ids:
        return {}
    placeholders = ", ".join("?" for _ in turn_ids)
    rows = conn.execute(
        f"""
        SELECT *, preview_200c AS preview, token_count AS direct_tokens
        FROM blocks WHERE turn_id IN ({placeholders}) ORDER BY turn_id, block_index LIMIT ? OFFSET ?
        """,
        (*turn_ids, limit, offset),
    )
    fields = (
        "id",
        "turn_id",
        "kind",
        "role",
        "content_hash",
        "args_hash",
        "target_path",
        "tool_name",
        "is_error",
        "preview",
        "blob_id",
        "token_count",
        "direct_tokens",
    )
    by_id = defaultdict(list)
    for row in rows:
        by_id[row["turn_id"]].append(
            {
                **{field: row[field] for field in fields},
                "from_exec": is_expanded_call(row),
            }
        )
    return by_id


def merge_blocks(
    blocks: list[dict], copies: list[dict], *, copy_positions: list[int] | None = None
) -> list[dict]:
    result = list(blocks)
    if not copies:
        return result
    by_content = defaultdict(deque)
    by_event = defaultdict(deque)
    unidentified = defaultdict(deque)
    for position, block in enumerate(blocks):
        key = _block_key(block)
        by_content[key].append(position)
        if event := block.get("event_key"):
            by_event[event].append(position)
        else:
            unidentified[key].append(position)
    used = set()

    def take(positions):
        while positions:
            position = positions.popleft()
            if position not in used:
                used.add(position)
                return position
        return None

    for block in copies:
        key = _block_key(block)
        event = block.get("event_key")
        if event:
            position = take(by_event[event])
            if position is None:
                position = take(unidentified[key])
        else:
            position = take(by_content[key])
        if position is not None:
            result[position]["is_error"] |= block["is_error"]
            if event:
                result[position]["event_key"] = event
        else:
            position = len(result)
            result.append(block)
        if copy_positions is not None:
            copy_positions.append(position)
    return result
