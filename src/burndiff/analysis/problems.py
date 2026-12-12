"""Evidence for navigation, never command arguments, output or message text."""

from collections import Counter, defaultdict
from dataclasses import asdict

from .exec_parser import execution_code
from .operations import merge_blocks, stored_blocks
from .quadratic import TOOL_OUTPUTS, RunBurn

COMMANDS = {"exec_command", "run_command", "Bash", "shell"}
SAFE_TOOLS = COMMANDS | {
    "read_file",
    "apply_patch",
    "view_image",
    "Read",
    "Write",
    "Edit",
}
CACHE_REASONS = {
    "tool_order_changed",
    "tools_changed",
    "system_changed",
    "prefix_changed",
    "compaction_or_history_edit",
    "compaction",
    "ttl_expired",
    "cached_content_changed",
}


def problem_order(item):
    return (
        {"cache": 1, "estimate": 2}.get(item["kind"], 0),
        -(item.get("tokens") or 0),
    )


def turn_problems(run_id, turn, entries):
    location = {
        "run_id": run_id,
        "turn_id": turn["id"],
        "number": turn["turn_index"] + 1,
        "session_id": turn["session_id"],
    }
    failures = Counter(
        (item["tool_name"], item["args_hash"])
        for item in entries
        if item["is_error"]
        and item["kind"] in TOOL_OUTPUTS
        and not item.get("replayed_event")
    )
    for position, block in enumerate(entries):
        target = f"op:{turn['id']}:{position}"
        if block["is_error"] and not block.get("replayed_event"):
            key = block["tool_name"], block["args_hash"]
            if block["kind"] == "tool_call" and failures[key]:
                failures[key] -= 1
                continue
            name = (block["tool_name"] or "").rsplit(":", 1)[-1]
            command = name in COMMANDS
            code = (
                execution_code(block["preview"])
                if command and block["kind"] in TOOL_OUTPUTS
                else None
            )
            yield dict(
                location,
                target=target,
                kind="command" if command else "tool",
                tool=name if name in SAFE_TOOLS else None,
                code=code if code and -255 <= code <= 255 else None,
            )
        elif block.get("waste") and not block["is_error"]:
            yield dict(
                location,
                target=target,
                kind="estimate",
                tokens=block["quadratic_tokens"],
            )
    target = f"turn:{turn['id']}"
    if 400 <= (turn["status_code"] or 0) <= 599:
        yield dict(location, target=target, kind="provider", code=turn["status_code"])
    if turn["cache_bust_confirmed"]:
        reason = turn["cache_bust_reason"]
        yield dict(
            location,
            target=target,
            kind="cache",
            tokens=turn["cache_bust_wasted_tokens"],
            reason=reason if reason in CACHE_REASONS else None,
        )


def overview_problems(
    conn, burn: RunBurn, waste_blocks: set[int], pairs: dict[int, int]
):
    copies = {
        pairs[key]: value for key, value in stored_blocks(conn, list(pairs)).items()
    }
    result = []
    for session in burn.sessions:
        blocks = defaultdict(list)
        for block in session.blocks:
            blocks[block.first_seen_turn].append(block)
        for turn in session.turns:
            original = blocks[turn["turn_index"]]
            paired = copies.get(turn["id"], [])
            entries = []
            if any(
                block.is_error or id(block) in waste_blocks for block in original
            ) or any(block["is_error"] for block in paired):
                entries = merge_blocks(
                    [
                        dict(asdict(block), waste=id(block) in waste_blocks)
                        for block in original
                    ],
                    paired,
                )
            result.extend(turn_problems(burn.run.id, turn, entries))
    return sorted(result, key=problem_order)
