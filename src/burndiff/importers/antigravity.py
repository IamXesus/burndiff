"""Normalize Antigravity planner responses and their positional tool results."""

import json
from collections import deque
from collections.abc import Iterable, Iterator
from dataclasses import replace
from pathlib import Path

from burndiff.analysis.exec_parser import is_exec_output_error, parse_shell_cmd
from burndiff.ir.configuration import record_inputs
from burndiff.ir.models import Block, Session, Turn, Usage

from .base import estimated_usage, number, obj, string, text_parts, tool_details


def _step(record: dict) -> tuple[str | None, dict]:
    step = obj(record.get("step")) or record
    kind = string(step.get("type") or step.get("step_type") or step.get("stepType"))
    kind = kind.removeprefix("CORTEX_STEP_TYPE_") if kind else None
    return kind, step


def matches(record: dict) -> bool:
    kind, _ = _step(record)
    return kind in {
        "PLANNER_RESPONSE",
        "GENERIC",
        "CHECKPOINT",
        "USER_INPUT",
        "ERROR_MESSAGE",
        "SYSTEM_MESSAGE",
    }


def conversation_id(path: Path) -> str | None:
    parts = path.parts
    for index in range(len(parts) - 2, -1, -1):
        if parts[index] == "brain":
            return parts[index + 1]
    return None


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


def _decode(value: object) -> object:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, RecursionError):
            pass
    return value


def _calls(value: object) -> Iterator[Block]:
    for item in value if isinstance(value, list) else ():
        call = obj(item)
        if not call:
            continue
        function = obj(call.get("function")) or call
        args = _decode(
            function.get("arguments", function.get("args", function.get("input")))
        )
        if isinstance(args, dict) and all(isinstance(v, str) for v in args.values()):
            # Compact logs encode each argument as JSON. Full logs keep native values.
            decoded = {key: _decode(value) for key, value in args.items()}
            if any(isinstance(v, str) and v != args[key] for key, v in decoded.items()):
                args = decoded
        name, path = tool_details(
            function.get("name") or function.get("tool_name"), args
        )
        if name == "run_command" and (cmd := string(obj(args).get("CommandLine"))):
            path = parse_shell_cmd(cmd).target_path
        yield Block(
            "tool_call", args, "assistant", target_path=path, tool_name=name, args=args
        )


def read_turns(
    records: Iterable[dict | None], fallback_session_id: str | None = None
) -> Iterator[Turn | None]:
    session = Session(fallback_session_id or "default")
    current = None
    queued = []
    calls = deque()
    compacted = False
    for record in records:
        if record is None:
            if current is not None:
                yield replace(
                    current,
                    blocks=list(current.blocks),
                    usage=current.usage or estimated_usage(current.blocks),
                )
            yield None
            continue
        kind, step = _step(record)
        if current is None:
            session_id = string(
                record.get("session_id")
                or record.get("conversation_id")
                or record.get("trajectory_id")
            )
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
            record_inputs(current)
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
                    is_error=(
                        bool(
                            call
                            and call.tool_name == "run_command"
                            and is_exec_output_error(result)
                        )
                        or any(
                            item.get("is_error") is True
                            or item.get("status") == "ERROR"
                            or bool(item.get("error"))
                            for item in (fields, step)
                        )
                    ),
                )
            )

    if current is not None:
        current.usage = current.usage or estimated_usage(current.blocks)
        yield current
