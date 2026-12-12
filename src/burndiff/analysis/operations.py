"""Merge paired operations in the order used for Waterfall links."""

from collections import Counter, defaultdict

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


def stored_blocks(conn, turn_ids: list[int]) -> dict[int, list[dict]]:
    if not turn_ids:
        return {}
    placeholders = ", ".join("?" for _ in turn_ids)
    rows = conn.execute(
        f"""
        SELECT *, preview_200c AS preview, token_count AS direct_tokens
        FROM blocks WHERE turn_id IN ({placeholders}) ORDER BY turn_id, block_index
        """,
        turn_ids,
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


def merge_blocks(blocks: list[dict], copies: list[dict]) -> list[dict]:
    result = list(blocks)
    existing = defaultdict(list)
    for block in blocks:
        existing[_block_key(block)].append(block)
    seen = Counter()
    for block in copies:
        key = _block_key(block)
        index = seen[key]
        seen[key] += 1
        if index < len(existing[key]):
            existing[key][index]["is_error"] |= block["is_error"]
        else:
            result.append(block)
    return result
