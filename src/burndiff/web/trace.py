"""Build the trace and expose bounded, redacted previews of recorded operations."""

import json
from collections import defaultdict
from dataclasses import asdict
from hashlib import sha256

from burndiff.analysis.compare import Metrics
from burndiff.analysis.exec_parser import execution_code
from burndiff.analysis.operations import merge_blocks, stored_blocks
from burndiff.analysis.overview import timestamp
from burndiff.analysis.pricing import PricingCatalog, price_for
from burndiff.analysis.problems import (
    COMMANDS,
    SAFE_TOOLS,
    problem_order,
    turn_problems,
)
from burndiff.analysis.prompt import prompt_blocks
from burndiff.analysis.quadratic import (
    TOOL_OUTPUTS,
    BlockBurn,
    RunBurn,
    _archived,
    _archived_lifetimes,
)
from burndiff.importers.base import obj, split_images
from burndiff.ir.configuration import message_category
from burndiff.ir.local_refs import resolve
from burndiff.ir.repo import Repository
from burndiff.ir.scrub import content_text, scrub, scrub_text

PREVIEW_BYTES = 16 * 1024


def context_category(block: BlockBurn) -> str:
    filename = (block.target_path or "").replace("\\", "/").split("/")[-1].upper()
    if block.kind in {"file_read", "tool_result"}:
        if filename == "SKILL.MD":
            return "skills"
        if filename in {"AGENTS.MD", "CLAUDE.MD"}:
            return "instructions"
        return "results"
    if block.kind == "msg":
        return message_category(block.role, block.preview)
    if block.kind in {"tool_call", "tool_schema", "thinking", "image"}:
        return block.kind
    return "other"


def bounded(text: str) -> str:
    return scrub_text(text).encode()[:PREVIEW_BYTES].decode(errors="ignore")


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
        "from_exec": block["from_exec"],
        "is_error": bool(block["is_error"]),
        "waste": waste,
        "children": [],
    }


def _parsed_blocks(provider: str, request: dict) -> list[dict]:
    result = []
    for position, block in prompt_blocks(provider, request):
        body = content_text(scrub(block.content))
        result.append(
            {
                "event_key": position if position[0] in ("call", "result") else None,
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


def _event_blocks(conn, row, previous, duplicate_id, *, full_text, copy_positions):
    repo = Repository(conn)
    turn_id = row["id"]
    stored = stored_blocks(conn, [turn_id] + ([duplicate_id] if duplicate_id else []))
    records = stored.get(turn_id, [])
    if _archived(row):
        window = [row]
        if previous is not None and not row["is_compaction"]:
            window.insert(0, previous)
        blocks = [
            asdict(block)
            for block in _archived_lifetimes(
                repo, window, [], use_prefix=False, measure=False, full_text=full_text
            )
            if block.first_seen_turn == row["turn_index"]
        ]
        for block in blocks:
            if not block["direct_tokens"]:
                block["direct_tokens"] = None
    else:
        blocks = records
    blocks = merge_blocks(
        blocks, stored.get(duplicate_id, []), copy_positions=copy_positions
    )
    if row["source"] == "proxy" and row["provider"] == "openai_responses":
        blocks = merge_blocks(blocks, _response_blocks(repo, records))
    return blocks


def _event(block):
    kind = block["kind"]
    name = (block["tool_name"] or "").rsplit(":", 1)[-1]
    role = block["role"]
    code = (
        execution_code(block["preview"])
        if kind in TOOL_OUTPUTS and name in COMMANDS
        else None
    )
    return {
        "event": kind
        if kind
        in {
            "msg",
            "tool_call",
            "tool_result",
            "file_read",
            "tool_schema",
            "thinking",
            "image",
            "request",
            "response",
        }
        else "op",
        "role": role
        if role in {"user", "assistant", "system", "developer", "tool"}
        else None,
        "tool": name if name in SAFE_TOOLS else None,
        "exit_code": code if code is not None and -255 <= code <= 255 else None,
        "is_error": bool(block["is_error"] or code),
    }


def replay_activity(conn, rows, copies):
    """Show a short sequence and the first failed result without opening archives."""
    activity = defaultdict(list)
    owners = {
        copies[row["id"]]["id"] if row["id"] in copies else row["id"]: row
        for row in rows
    }
    if not owners:
        return activity
    ids = ",".join("?" for _ in owners)
    blocks = conn.execute(
        f"""WITH failures AS (
                SELECT turn_id, COALESCE(MIN(block_index) FILTER (WHERE kind IN ('tool_result','file_read')),
                                         MIN(block_index)) AS failed
                FROM blocks WHERE turn_id IN ({ids}) AND is_error GROUP BY turn_id
            )
            SELECT turn_id, block_index, kind, role, tool_name, is_error, preview_200c AS preview
            FROM blocks LEFT JOIN failures USING (turn_id) WHERE turn_id IN ({ids})
            AND (block_index < 4 OR block_index = failed) ORDER BY turn_id, block_index""",
        (*owners, *owners),
    )
    for block in blocks:
        row = owners[block["turn_id"]]
        event = _event(block)
        if row["id"] in copies or not _archived(row):
            event["index"] = block["block_index"]
            if event["is_error"]:
                event["target"] = f"op:{block['turn_id']}:{block['block_index']}"
        activity[row["id"]].append(event)
    return activity


def _preview(conn, repo, block):
    body = (
        repo.read_blob(block["blob_id"]).decode()
        if block.get("blob_id")
        else (resolve(conn, block) if block.get("id") else None) or block["preview"]
    )
    try:
        content = json.loads(body)
    except (ValueError, RecursionError):
        content = body
    content, _ = split_images(scrub(content), block["role"])
    safe = scrub_text(content_text(content)).encode()
    return {
        "preview": safe[:PREVIEW_BYTES].decode(errors="ignore"),
        "truncated": len(safe) > PREVIEW_BYTES,
    }


def operation_page(
    conn,
    row,
    previous,
    duplicate_id,
    offset,
    limit,
    *,
    target_index,
    from_copy,
    preview,
):
    turn_id = row["id"]
    blocks = None
    if (
        _archived(row)
        or duplicate_id
        or (row["source"] == "proxy" and row["provider"] == "openai_responses")
    ):
        copy_positions = [] if from_copy else None
        blocks = _event_blocks(
            conn,
            row,
            previous,
            duplicate_id,
            full_text=preview,
            copy_positions=copy_positions,
        )
        if target_index is not None and copy_positions is not None:
            if target_index >= len(copy_positions):
                return None, None
            target_index = copy_positions[target_index]
    if target_index is not None:
        offset = target_index // limit * limit
    if blocks is not None:
        total = len(blocks)
        blocks = blocks[offset : offset + limit]
    else:
        total = conn.execute(
            "SELECT COUNT(*) FROM blocks WHERE turn_id=?", (turn_id,)
        ).fetchone()[0]
        blocks = stored_blocks(
            conn, [turn_id], limit=limit, offset=min(offset, total)
        ).get(turn_id, [])
    operations = []
    for index, block in enumerate(blocks, offset):
        op = _operation(block, turn_id, index)
        op.update(_event(block))
        if op["event"] == "op":
            op["kind"] = "op"
        op["label"] = op["tool"] or op["kind"]
        if preview and index == target_index:
            op.update(_preview(conn, Repository(conn), block))
        operations.append(op)
    return {
        "total": total,
        "offset": offset,
        "limit": limit,
        "items": operations,
    }, target_index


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
    conn,
    burn: RunBurn,
    pairs: dict[int, int],
    copies: dict,
    evidence: dict[int, list[dict]],
    catalog: PricingCatalog,
) -> tuple[dict, list[dict]]:
    problems = []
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
                dict(
                    asdict(block),
                    evidence=evidence.get(id(block), ()),
                    waste=any(
                        item["saved_tokens"] for item in evidence.get(id(block), ())
                    ),
                    category=context_category(block),
                )
            )
        previous = None
        sessions = {}
        for turn in session.turns:
            turn_id, index, stage = turn["id"], turn["turn_index"], turn["stage"]
            duplicate = copies.get(alias.get(turn_id))
            compacted = bool(
                turn["is_compaction"]
                or (duplicate is not None and duplicate["is_compaction"])
            )
            blocks = merge_blocks(
                per_turn[index], capture_blocks.get(alias.get(turn_id), [])
            )
            blocks = merge_blocks(
                blocks, _response_blocks(repo, capture_blocks.get(turn_id, []))
            )
            problems.extend(turn_problems(burn.run.id, turn, blocks))
            ops = [
                _operation(block, turn_id, i, waste=block.get("waste", False))
                for i, block in enumerate(blocks)
            ]
            for operation, block in zip(ops, blocks, strict=True):
                if "category" in block:
                    if block["kind"] == "file_read":
                        operation["repeat_of"] = next(
                            (
                                item["repeat_of"]
                                for item in block["evidence"]
                                if item["kind"] == "read"
                            ),
                            None,
                        )
                    operation.update(
                        category=block["category"],
                        last_seen_turn=block["last_seen_turn"],
                    )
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
            price = price_for(turn["model"], turn["input_tokens"], catalog)
            node = {
                "id": f"turn:{turn_id}",
                "type": "turn",
                "turn_id": turn_id,
                "turn_index": index,
                "session_id": session.id,
                "input_tokens": turn["input_tokens"],
                "cached_read_tokens": turn["cached_read_tokens"],
                "cache_write_tokens": turn["cache_write_tokens"],
                "usage_source": turn["usage_source"],
                "input_rates": [price.input, price.cached_read] if price else None,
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
                "is_compaction": compacted,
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
    return root, sorted(problems, key=problem_order)


def payload_blocks(
    conn, row, duplicate_id: int | None, *, previews: bool = True
) -> list[dict]:
    repo = Repository(conn)
    ids = [row["id"]] + ([duplicate_id] if duplicate_id is not None else [])
    stored = stored_blocks(conn, ids)
    blocks = stored.get(row["id"], [])
    if row["req_blob_id"] is not None:
        request = json.loads(repo.read_blob(row["req_blob_id"]))
        parsed = _parsed_blocks(row["provider"], request)
        blocks = merge_blocks(
            parsed, [block for block in blocks if block["kind"] != "request"]
        )
    if row["provider"] == "openai_responses":
        blocks = merge_blocks(blocks, _response_blocks(repo, stored.get(row["id"], [])))
    blocks = merge_blocks(blocks, stored.get(duplicate_id, []))
    result = []
    for index, block in enumerate(blocks):
        operation = _operation(block, row["id"], index)
        result.append(operation)
        if not previews:
            continue
        operation.update(_preview(conn, repo, block))
    return result
