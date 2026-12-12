"""Import Codex rollouts, counting one turn per response rather than per task."""

from collections.abc import Iterable, Iterator
from dataclasses import replace

from burndiff.analysis.prompt import Calls, call_blocks, response_context, result_blocks
from burndiff.ir.configuration import EFFORTS, fingerprint, observation, record_inputs
from burndiff.ir.models import Block, Session, Turn, Usage

from .base import JsonlRecords, content_blocks, number, obj, parse_line, string


def matches(record: dict) -> bool:
    return record.get("type") in (
        "session_meta",
        "turn_context",
        "response_item",
        "event_msg",
        "token_usage_record",
        "compacted",
        "additional_tools",
        "reasoning",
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


def watch_snapshot_end(
    records: JsonlRecords, modern_totals: set[int], *, follow: bool
) -> int:
    pending_legacy = None
    for line in records.lines():
        if b'"token_usage_record"' not in line and not (
            follow and (b'"token_count"' in line or b'"task_complete"' in line)
        ):
            continue
        kind, data = _entry(parse_line(line) or {})
        if kind == "token_usage_record" and _usage(data.get("usage")) is not None:
            if (total := _total(_thread_usage(data))) is not None:
                modern_totals.add(total)
            pending_legacy = None
        elif follow and kind == "event_msg":
            if data.get("type") == "token_count":
                info = obj(data.get("info")) or data
                total = _total(info.get("total_token_usage", info.get("total")))
                if total is not None and total not in modern_totals:
                    pending_legacy = records.bytes_read - len(line)
            elif data.get("type") == "task_complete":
                pending_legacy = None
    # The last legacy counter may be a mirror of the next provider record.
    return records.bytes_read if pending_legacy is None else pending_legacy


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


def _item(
    data: dict,
    calls: dict[str, Calls],
    seen_exec_calls: set[str],
    seen_exec_outputs: set[str],
) -> list[Block]:
    context = response_context(data)
    if context is not None:
        return context
    kind = data.get("type")
    if kind == "message":
        return content_blocks("msg", data.get("content"), string(data.get("role")))
    call_id = string(data.get("call_id"))
    if kind in ("function_call", "custom_tool_call"):
        if call_id in seen_exec_calls:
            return []
        entries = call_blocks(
            data.get("name"),
            data.get("arguments", data.get("input")),
            custom=kind == "custom_tool_call",
        )
        if call_id is not None:
            if entries[0][0].token_count is not None:
                seen_exec_calls.add(call_id)
            calls[call_id] = entries
        return [block for block, _ in entries]
    if kind in ("function_call_output", "custom_tool_call_output"):
        if call_id in seen_exec_outputs:
            return []
        origins = calls.pop(call_id, [])
        if call_id is not None and call_id in seen_exec_calls:
            seen_exec_outputs.add(call_id)
        results, images = result_blocks(
            data.get("output"),
            data.get("name"),
            origins,
            data.get("is_error") is True or data.get("success") is False,
            custom=kind == "custom_tool_call_output",
        )
        return results + images
    return []


def read_turns(
    records: Iterable[dict | None], modern_totals: set[int]
) -> Iterator[Turn | None]:
    session = Session()
    model = None
    effort = None
    baseline = {}
    context = {}
    provider = "openai"
    task_turn_id = None
    current = None
    blocks = []
    calls = {}
    seen_exec_calls = set()
    seen_exec_outputs = set()
    seen_responses = set()
    seen_totals = set()
    previous = Usage()
    compacted = False

    for record in records:
        if record is None:
            if current is not None:
                # Blocks between usage records belong to the next response.
                yield replace(current, blocks=list(current.blocks))
            yield None
            continue
        kind, data = _entry(record)
        timestamp = string(record.get("timestamp"))
        if kind == "session_meta":
            baseline = observation(data)
            context = {}
            model = effort = task_turn_id = None
            session = Session(string(data.get("id")) or "default", started_at=timestamp)
            provider = string(data.get("model_provider")) or provider
        elif kind == "turn_context":
            context = observation(data)
            if baseline.get("project", "").startswith("repo-") and "git" not in data:
                context.pop("project", None)
            model = string(data.get("model"))
            effort = string(data.get("effort"))
            task_turn_id = string(data.get("turn_id"))
        elif kind == "compacted":
            if current is None:
                compacted = True
            else:
                current.is_compaction = True
        elif kind in ("response_item", "additional_tools", "reasoning"):
            if kind != "response_item" and "type" not in data:
                data = {**data, "type": kind}
            blocks.extend(_item(data, calls, seen_exec_calls, seen_exec_outputs))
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
        config = baseline | context
        for key in ("instructions", "skills", "schemas"):
            if key in baseline and key in context:
                config[key] = fingerprint([baseline[key], context[key]])
        if config:
            meta["config_v1"] = config
        observed = string(data.get("reasoning_effort")) or effort
        if observed in EFFORTS:
            meta["reasoning_effort"] = observed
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
        record_inputs(current)
        blocks = []
        compacted = False

    if current is not None:
        current.blocks.extend(blocks)
        yield current
