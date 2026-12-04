"""Import Codex rollouts, counting one turn per response rather than per task."""

import json
from collections.abc import Iterable, Iterator

from burndiff.ir.models import Block, Session, Turn, Usage

from .base import number, obj, string, text_parts, tool_details


def matches(record: dict) -> bool:
    return record.get("type") in (
        "session_meta",
        "turn_context",
        "response_item",
        "event_msg",
        "token_usage_record",
        "compacted",
    )


def _entry(record: dict) -> tuple[object, dict]:
    kind = record.get("type")
    payload = obj(record.get("payload")) or record
    if kind == "event_msg" and payload.get("type") == "token_usage_record":
        kind = "token_usage_record"
    return kind, payload


def _count(data: dict, long: str, short: str) -> int | None:
    return number(data.get(long, data.get(short)))


def _usage(data: object) -> Usage | None:
    fields = obj(data)
    full_input = _count(fields, "input_tokens", "in")
    output = _count(fields, "output_tokens", "out")
    if full_input is None or output is None:
        return None
    cached = _count(fields, "cached_input_tokens", "cached") or 0
    written = _count(fields, "cache_write_input_tokens", "cache_write") or 0
    if cached + written > full_input:
        cached = min(cached, full_input)
        return Usage(full_input, output, cached, full_input - cached, "truncated")
    return Usage(full_input, output, cached, written)


def _total(value: object) -> int | None:
    if type(value) is int:
        return number(value)
    fields = obj(value)
    total = number(fields.get("total_tokens"))
    if total is not None:
        return total
    usage = _usage(fields)
    if usage is not None:
        return usage.input_tokens + usage.output_tokens
    return None


def _thread_usage(data: dict) -> object:
    for key in ("thread_token_usage", "thread_tot", "total_token_usage"):
        if key in data:
            return data[key]
    return None


def modern_total(record: dict) -> int | None:
    kind, data = _entry(record)
    if kind == "token_usage_record" and _usage(data.get("usage")) is not None:
        return _total(_thread_usage(data))
    return None


def _delta(total: Usage, previous: Usage) -> Usage | None:
    if (
        total.input_tokens < previous.input_tokens
        or total.output_tokens < previous.output_tokens
    ):
        return None
    return _usage(
        {
            "in": total.input_tokens - previous.input_tokens,
            "out": total.output_tokens - previous.output_tokens,
            "cached": max(0, total.cached_read_tokens - previous.cached_read_tokens),
            "cache_write": max(
                0, total.cache_write_tokens - previous.cache_write_tokens
            ),
        }
    )


def _item(data: dict, calls: dict[str, Block]) -> Block | None:
    kind = data.get("type")
    if kind == "message":
        return Block("msg", text_parts(data.get("content")), string(data.get("role")))
    if kind == "reasoning":
        return Block("thinking", text_parts(data.get("summary")), "assistant")
    call_id = string(data.get("call_id"))
    if kind in ("function_call", "custom_tool_call"):
        args = data.get("arguments", data.get("input"))
        if isinstance(args, str) and kind == "function_call":
            try:
                args = json.loads(args)
            except (ValueError, RecursionError):
                pass
        name, path = tool_details(data.get("name"), args)
        block = Block(
            "tool_call", args, "assistant", target_path=path, tool_name=name, args=args
        )
        if call_id:
            calls[call_id] = block
        return block
    if kind in ("function_call_output", "custom_tool_call_output"):
        call = calls.pop(call_id, None)
        path = call.target_path if call else None
        return Block(
            "file_read" if path else "tool_result",
            text_parts(data.get("output")),
            "tool",
            target_path=path,
            tool_name=call.tool_name if call else None,
            args=call.args if call else None,
            is_error=data.get("is_error") is True or data.get("success") is False,
        )
    return None


def read_turns(records: Iterable[dict], modern_totals: set[int]) -> Iterator[Turn]:
    session = Session()
    model = None
    provider = "openai"
    task_turn_id = None
    current = None
    blocks = []
    calls = {}
    seen_responses = set()
    seen_totals = set()
    previous = Usage()
    compacted = False

    for record in records:
        kind, data = _entry(record)
        timestamp = string(record.get("timestamp"))
        if kind == "session_meta":
            session = Session(string(data.get("id")) or "default", started_at=timestamp)
            provider = string(data.get("model_provider")) or provider
        elif kind == "turn_context":
            model = string(data.get("model")) or model
            task_turn_id = string(data.get("turn_id"))
        elif kind == "compacted":
            if current is None:
                compacted = True
            else:
                current.is_compaction = True
        elif kind == "response_item":
            block = _item(data, calls)
            if block is not None:
                blocks.append(block)
        elif kind == "token_usage_record":
            response_id = string(data.get("response_id"))
            usage = _usage(data.get("usage"))
            if usage is None or response_id in seen_responses:
                continue
            if response_id is not None:
                seen_responses.add(response_id)
            previous = _usage(_thread_usage(data)) or previous
        elif kind == "event_msg" and data.get("type") == "token_count":
            info = obj(data.get("info")) or data
            totals = info.get("total_token_usage", info.get("total"))
            total = _total(totals)
            accumulated = _usage(totals)
            usage = _usage(info.get("last_token_usage", info.get("last")))
            if usage is None and accumulated is not None:
                usage = _delta(accumulated, previous)
            previous = accumulated or previous
            if total in modern_totals or total in seen_totals or usage is None:
                continue
            if total is not None:
                seen_totals.add(total)
            response_id = None
        else:
            continue

        if kind not in ("token_usage_record", "event_msg"):
            continue
        if current is not None:
            yield current
        context_id = string(data.get("turn_id")) or task_turn_id
        meta = {}
        if context_id:
            meta["turn_id"] = context_id
        if response_id:
            meta["provider_response_id"] = response_id
        current = Turn(
            session,
            current.turn_index + 1 if current else 0,
            provider,
            source_turn_id=response_id or context_id,
            timestamp=timestamp,
            model=string(data.get("model")) or model,
            usage=usage,
            is_compaction=compacted,
            blocks=blocks,
            meta=meta or None,
        )
        blocks = []
        compacted = False

    if current is not None:
        current.blocks.extend(blocks)
        yield current
