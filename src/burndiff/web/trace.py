"""Build the trace and expose bounded, redacted previews of recorded operations."""

import json
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256

from burndiff.analysis.compare import Metrics
from burndiff.analysis.overview import timestamp
from burndiff.analysis.prompt import prompt_blocks
from burndiff.analysis.quadratic import RunBurn
from burndiff.importers.base import obj, split_images
from burndiff.ir.repo import Repository, is_expanded_call
from burndiff.ir.scrub import content_text, scrub, scrub_text

PREVIEW_BYTES = 16 * 1024


def bounded(text: str) -> str:
    return scrub_text(text).encode()[:PREVIEW_BYTES].decode(errors="ignore")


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


def _operation(block: dict, turn_id: int, index: int, *, waste: bool = False) -> dict:
    kind = block["kind"]
    tool = block["tool_name"] or ""
    if kind == "tool_call":
        short = tool.rsplit(":", 1)[-1]
        if short == "view_image":
            kind = "image"
        elif block["target_path"] and short != "apply_patch":
            kind = "file_read"
        elif short == "exec_command":
            kind = "shell"
        elif ":" in tool or tool.startswith("mcp__"):
            kind = "mcp"
        elif block["from_exec"]:
            kind = "exec"
    return {
        "id": f"op:{turn_id}:{index}",
        "type": "op",
        "kind": kind,
        "label": block["target_path"] or tool or block["role"] or kind,
        "turn_id": turn_id,
        "direct_tokens": block["direct_tokens"],
        "preview": bounded(block["preview"]),
        "from_exec": block["from_exec"],
        "is_error": bool(block["is_error"]),
        "waste": waste,
        "children": [],
    }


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
        "id", "turn_id", "kind", "role", "content_hash", "args_hash", "target_path",
        "tool_name", "is_error", "preview", "blob_id", "token_count", "direct_tokens",
    )
    by_id = defaultdict(list)
    for row in rows:
        by_id[row["turn_id"]].append(
            {**{field: row[field] for field in fields}, "from_exec": is_expanded_call(row)}
        )
    return by_id


def _merge_blocks(blocks: list[dict], copies: list[dict]) -> list[dict]:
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


def _parsed_blocks(provider: str, request: dict) -> list[dict]:
    result = []
    for _, block in prompt_blocks(provider, request):
        body = content_text(scrub(block.content))
        result.append(
            {
                "kind": block.kind,
                "role": block.role,
                "target_path": block.target_path,
                "tool_name": block.tool_name,
                "is_error": block.is_error,
                "preview": body,
                "blob_id": None,
                "direct_tokens": block.token_count,
                "from_exec": block.kind == "tool_call"
                and block.token_count is not None,
                "content_hash": sha256(body.encode()).hexdigest(),
                "args_hash": sha256(
                    content_text(scrub(block.args)).encode()
                ).hexdigest()
                if block.args is not None
                else None,
            }
        )
    return result


def _response_blocks(repo: Repository, records: list[dict]) -> list[dict]:
    result = []
    for record in records:
        if record["kind"] != "response" or record["blob_id"] is None:
            continue
        try:
            response = json.loads(repo.read_blob(record["blob_id"]))
        except (ValueError, RecursionError):
            continue
        if isinstance(response, list):
            output = [
                event["item"]
                for event in map(obj, response)
                if event.get("type") == "response.output_item.done" and "item" in event
            ]
            if not output:
                complete = next(
                    (
                        obj(event.get("response"))
                        for event in map(obj, reversed(response))
                        if event.get("type") == "response.completed"
                    ),
                    {},
                )
                output = complete.get("output")
        else:
            output = obj(response).get("output")
        if isinstance(output, list):
            result.extend(_parsed_blocks("openai_responses", {"input": output}))
    return result


def _span(node: dict, turns: list[dict]) -> None:
    metrics = Metrics()
    for turn in turns:
        metrics.add_turn(turn["usage"])
    start = min((turn["offset_ms"] for turn in turns), default=0)
    end = max(
        (turn["offset_ms"] + (turn["duration_ms"] or 0) for turn in turns),
        default=start,
    )
    node.update(
        offset_ms=start,
        duration_ms=end - start if turns else None,
        total_tokens=metrics.total_tokens,
        cost_usd=metrics.cost_usd,
        cost_partial=metrics.cost_partial,
        turns=metrics.turns,
        cache_bust=any(turn["cache_bust"] for turn in turns),
        waste=any(turn["waste"] for turn in turns),
        is_error=any(turn["is_error"] for turn in turns),
        is_compaction=any(turn["is_compaction"] for turn in turns),
    )


def trace_tree(
    conn, burn: RunBurn, pairs: dict[int, int], copies: dict, waste_blocks: set[int]
) -> dict:
    repo = Repository(conn)
    proxy_ids = [
        turn["id"]
        for session in burn.sessions
        for turn in session.turns
        if turn["provider"] == "openai_responses" and turn["source"] == "proxy"
    ]
    capture_blocks = stored_blocks(conn, [*pairs, *proxy_ids])
    dates = [
        date
        for session in burn.sessions
        for turn in session.turns
        if (date := timestamp(turn["timestamp"])) is not None
    ]
    origin = min(dates, default=None)
    alias = {canonical: duplicate for duplicate, canonical in pairs.items()}
    stages = {}
    all_turns = []
    for session in burn.sessions:
        per_turn = defaultdict(list)
        for block in session.blocks:
            per_turn[block.first_seen_turn].append(
                dict(asdict(block), waste=id(block) in waste_blocks)
            )
        previous = None
        sessions = {}
        for turn in session.turns:
            turn_id, index, stage = turn["id"], turn["turn_index"], turn["stage"]
            duplicate = copies.get(alias.get(turn_id))
            blocks = _merge_blocks(
                per_turn[index], capture_blocks.get(alias.get(turn_id), [])
            )
            blocks = _merge_blocks(
                blocks, _response_blocks(repo, capture_blocks.get(turn_id, []))
            )
            ops = [
                _operation(block, turn_id, i, waste=block.get("waste", False))
                for i, block in enumerate(blocks)
            ]
            date = timestamp(turn["timestamp"])
            duration = turn["latency_ms"]
            start = date
            if duration is None and date and previous:
                duration = max(0, round((date - previous).total_seconds() * 1000))
                start = min(previous, date)
            offset = (
                round((start - origin).total_seconds() * 1000)
                if start and origin
                else 0
            )
            if date:
                previous = date
            node = {
                "id": f"turn:{turn_id}",
                "type": "turn",
                "turn_id": turn_id,
                "turn_index": index,
                "label": str(index + 1),
                "stage": stage,
                "source": turn["source"],
                "model": turn["model"],
                "timestamp": turn["timestamp"],
                "context_id": turn["legacy_context_id"]
                or (duplicate["legacy_context_id"] if duplicate is not None else None),
                "offset_ms": offset,
                "duration_ms": duration,
                "total_tokens": turn["input_tokens"] + turn["output_tokens"],
                "cost_usd": turn["cost_usd"],
                "cache_bust": bool(turn["cache_bust_confirmed"]),
                "waste": any(op["waste"] for op in ops),
                "is_error": bool(
                    (turn["status_code"] or 0) >= 400
                    or any(op["is_error"] for op in ops)
                ),
                "is_compaction": bool(
                    turn["is_compaction"]
                    or (duplicate is not None and duplicate["is_compaction"])
                ),
                "usage": turn,
                "children": ops,
            }
            all_turns.append(node)
            sessions.setdefault(stage, []).append(node)
        for stage, turns in sessions.items():
            session_node = {
                "id": f"session:{session.id}:{stage}",
                "type": "session",
                "label": str(session.id),
                "source": turns[0]["source"],
                "children": turns,
            }
            _span(session_node, turns)
            stages.setdefault(stage, []).append(session_node)
    order = {"plan": 0, "dev": 1, "review": 2}
    children = []
    for stage in sorted(stages, key=lambda name: (order.get(name, 3), name)):
        node = {
            "id": f"stage:{stage}",
            "type": "stage",
            "label": stage,
            "children": stages[stage],
        }
        _span(node, [turn for session in stages[stage] for turn in session["children"]])
        children.append(node)
    root = {
        "id": f"run:{burn.run.id}",
        "type": "task",
        "label": burn.run.label,
        "children": children,
    }
    _span(root, all_turns)
    for turn in all_turns:
        del turn["usage"]
    return root


def payload_blocks(conn, row, duplicate_id: int | None) -> list[dict]:
    repo = Repository(conn)
    ids = [row["id"]] + ([duplicate_id] if duplicate_id is not None else [])
    stored = stored_blocks(conn, ids)
    blocks = stored.get(row["id"], [])
    if row["req_blob_id"] is not None:
        request = json.loads(repo.read_blob(row["req_blob_id"]))
        parsed = _parsed_blocks(row["provider"], request)
        blocks = _merge_blocks(
            parsed, [block for block in blocks if block["kind"] != "request"]
        )
    if row["provider"] == "openai_responses":
        blocks = _merge_blocks(
            blocks, _response_blocks(repo, stored.get(row["id"], []))
        )
    blocks = _merge_blocks(blocks, stored.get(duplicate_id, []))
    result = []
    for index, block in enumerate(blocks):
        body = (
            repo.read_blob(block["blob_id"]).decode()
            if block["blob_id"]
            else block["preview"]
        )
        try:
            content = json.loads(body)
        except (ValueError, RecursionError):
            content = body
        content, _ = split_images(scrub(content), block["role"])
        safe = content_text(content)
        operation = _operation(dict(block, preview=safe), row["id"], index)
        operation["truncated"] = len(scrub_text(safe).encode()) > PREVIEW_BYTES
        result.append(operation)
    return result
