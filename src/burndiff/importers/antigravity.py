"""Normalize Antigravity planner responses and their positional tool results."""

import json
from collections import deque
from collections.abc import Iterable, Iterator

from burndiff.ir.models import Block, Session, Turn, Usage

from .base import estimated_usage, number, obj, string, text_parts, tool_details


def _step(record: dict) -> tuple[str | None, dict]:
    step = obj(record.get("step")) or record
    kind = string(step.get("type") or step.get("step_type") or step.get("stepType"))
    kind = kind.removeprefix("CORTEX_STEP_TYPE_") if kind else None
    return kind, step


def matches(record: dict) -> bool:
    kind, _ = _step(record)
    return kind in {"PLANNER_RESPONSE", "GENERIC", "CHECKPOINT", "USER_INPUT"}


def _usage(data: dict, step: dict) -> Usage | None:
    usage = (
        obj(data.get("usage") or data.get("token_usage") or step.get("usage")) or data
    )
    uncached = number(usage.get("input_tokens"))
    output = number(usage.get("output_tokens"))
    if uncached is None or output is None:
        return None
    cached = number(usage.get("cache_read_tokens")) or 0
    written = number(usage.get("cache_write_tokens")) or 0
    return Usage(uncached + cached + written, output, cached, written)


def _calls(value: object) -> Iterator[Block]:
    for item in value if isinstance(value, list) else ():
        call = obj(item)
        if not call:
            continue
        function = obj(call.get("function")) or call
        args = function.get("arguments", function.get("args", function.get("input")))
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except (ValueError, RecursionError):
                pass
        name, path = tool_details(
            function.get("name") or function.get("tool_name"), args
        )
        yield Block(
            "tool_call", args, "assistant", target_path=path, tool_name=name, args=args
        )


def read_turns(records: Iterable[dict]) -> Iterator[Turn]:
    session = Session()
    current = None
    queued = []
    calls = deque()
    compacted = False
    for record in records:
        kind, step = _step(record)
        if current is None:
            session_id = string(record.get("session_id") or record.get("trajectory_id"))
            if session_id:
                session = Session(session_id)

        if kind == "PLANNER_RESPONSE":
            if current is not None:
                current.usage = current.usage or estimated_usage(current.blocks)
                yield current
            data = (
                obj(step.get("planner_response") or step.get("plannerResponse")) or step
            )
            current = Turn(
                session,
                current.turn_index + 1 if current else 0,
                "antigravity",
                source_turn_id=string(step.get("id")),
                timestamp=next(
                    (
                        value
                        for key in ("timestamp", "created_at", "createdAt")
                        for item in (record, step)
                        if (value := string(item.get(key)))
                    ),
                    None,
                ),
                model=string(data.get("model") or step.get("model")),
                usage=_usage(data, step),
                is_compaction=compacted,
                blocks=queued,
            )
            compacted = False
            queued = []
            text = (
                data.get("text")
                or data.get("response")
                or data.get("content")
                or step.get("content")
            )
            if thinking := data.get("thinking") or step.get("thinking"):
                current.blocks.append(
                    Block("thinking", text_parts(thinking), "assistant")
                )
            if text is not None:
                current.blocks.append(Block("msg", text_parts(text), "assistant"))
            calls = deque(_calls(data.get("tool_calls", data.get("toolCalls"))))
            current.blocks.extend(calls)
        elif kind == "USER_INPUT":
            data = (
                step.get("user_input")
                or step.get("userInput")
                or step.get("text")
                or step.get("content")
            )
            if data is not None:
                text = obj(data).get("text", obj(data).get("content", data))
                queued.append(Block("msg", text_parts(text), "user"))
        elif kind == "CHECKPOINT":
            if current is None:
                compacted = True
            else:
                current.is_compaction = True
        elif kind == "GENERIC" and current is not None:
            data = step.get("generic", step)
            fields = obj(data)
            result = fields.get(
                "output", fields.get("result", fields.get("content", data))
            )
            call = calls.popleft() if calls else None
            path = call.target_path if call else None
            current.blocks.append(
                Block(
                    "file_read" if path else "tool_result",
                    text_parts(result),
                    "tool",
                    target_path=path,
                    tool_name=call.tool_name if call else None,
                    args=call.args if call else None,
                    is_error=any(
                        item.get("is_error") is True
                        or item.get("status") == "ERROR"
                        or bool(item.get("error"))
                        for item in (fields, step)
                    ),
                )
            )

    if current is not None:
        current.usage = current.usage or estimated_usage(current.blocks)
        yield current
