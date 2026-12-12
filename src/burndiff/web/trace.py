"""Build the trace and expose bounded, redacted previews of recorded operations."""

import json
from collections import defaultdict
from dataclasses import asdict
from hashlib import sha256

from burndiff.analysis.compare import Metrics
from burndiff.analysis.operations import merge_blocks, stored_blocks
from burndiff.analysis.overview import timestamp
from burndiff.analysis.pricing import PricingCatalog, price_for
from burndiff.analysis.problems import problem_order, turn_problems
from burndiff.analysis.prompt import prompt_blocks
from burndiff.analysis.quadratic import BlockBurn, RunBurn
from burndiff.importers.base import obj, split_images
from burndiff.ir.local_refs import resolve
from burndiff.ir.repo import Repository
from burndiff.ir.scrub import REDACTED, content_text, scrub, scrub_text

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
        header = block.preview.lstrip().lower()
        if header.startswith(("<skill>", "<skills_instructions>", "# skill.md\n")):
            return "skills"
        if block.role in {"developer", "system"} or header.startswith(
            (
                "# agents.md instructions",
                "<instructions>",
                "# agents.md\n",
            )
        ):
            return "instructions"
        return "messages"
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


def _read_origin(block: dict, operation: dict, reads: dict, repo: Repository) -> str | None:
    path = block["target_path"]
    if not path or REDACTED in path or block["replayed_event"]:
        return None
    if (
        block["is_error"]
        or block["read_unverified"]
        or not block["content_hash"]
        or not block["preview"]
        or not block["direct_tokens"]
    ):
        reads.pop(path, None)
        return None
    identity = (block["content_hash"], block["tool_name"], block["args_hash"])
    previous = reads.get(path)
    if previous and previous[0] == identity and previous[1] >= block["last_seen_turn"]:
        blob_id = block["read_blob_id"]
        if blob_id and REDACTED.encode() in repo.read_blob(blob_id):
            return None
        return previous[2]
    reads[path] = (identity, block["last_seen_turn"], operation["id"])
    return None


def trace_tree(
    conn, burn: RunBurn, pairs: dict[int, int], copies: dict, waste_blocks: set[int],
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
                    waste=id(block) in waste_blocks,
                    category=context_category(block),
                )
            )
        previous = None
        reads = {}
        sessions = {}
        for turn in session.turns:
            turn_id, index, stage = turn["id"], turn["turn_index"], turn["stage"]
            duplicate = copies.get(alias.get(turn_id))
            compacted = bool(
                turn["is_compaction"]
                or (duplicate is not None and duplicate["is_compaction"])
            )
            if compacted:
                reads.clear()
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
                        operation["repeat_of"] = _read_origin(block, operation, reads, repo)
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
        body = (
            repo.read_blob(block["blob_id"]).decode()
            if block["blob_id"]
            else (resolve(conn, block) if block.get("id") else None) or block["preview"]
        )
        try:
            content = json.loads(body)
        except (ValueError, RecursionError):
            content = body
        content, _ = split_images(scrub(content), block["role"])
        safe = content_text(content)
        operation["preview"] = bounded(safe)
        operation["truncated"] = len(scrub_text(safe).encode()) > PREVIEW_BYTES
    return result
