"""Import the documented subset of Claude Code session JSONL.

Supports user and assistant messages, text/thinking, tool use/results, compact
boundaries and sidechain sessions. Assistant fragments of one response share
message.id and usage. Validation uses synthetic fixtures; the work VM has no
live sample for this package.

https://code.claude.com/docs/en/agent-sdk/sessions
https://code.claude.com/docs/en/agent-sdk/cost-tracking
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace

from burndiff.ir.configuration import observation, record_inputs
from burndiff.ir.models import Block, Session, Turn, Usage

from .base import estimated_usage, number, obj, string, text_parts, tool_details


@dataclass
class SessionState:
    session: Session
    current: Turn | None = None
    queued: list[Block] = field(default_factory=list)
    calls: dict[str, Block] = field(default_factory=dict)
    compacted: bool = False


def matches(record: dict) -> bool:
    kind = record.get("type")
    if kind == "system":
        return record.get("subtype") == "compact_boundary"
    return kind in ("assistant", "user") and isinstance(record.get("message"), dict)


def _usage(message: dict) -> Usage | None:
    usage = obj(message.get("usage"))
    uncached = number(usage.get("input_tokens"))
    output = number(usage.get("output_tokens"))
    if uncached is None or output is None:
        return None
    cached = number(usage.get("cache_read_input_tokens")) or 0
    written = number(usage.get("cache_creation_input_tokens")) or 0
    return Usage(uncached + cached + written, output, cached, written)


def _blocks(content: object, role: str, state: SessionState) -> Iterator[Block]:
    if isinstance(content, str):
        yield Block("msg", content, role)
    for item in content if isinstance(content, list) else ():
        data = obj(item)
        kind = data.get("type")
        if kind in ("text", "thinking"):
            text = data.get(kind)
            if isinstance(text, str):
                yield Block("msg" if kind == "text" else kind, text, role)
        elif kind == "tool_use":
            args = data.get("input")
            name, path = tool_details(data.get("name"), args)
            block = Block(
                "tool_call", args, role, target_path=path, tool_name=name, args=args
            )
            call_id = string(data.get("id"))
            if call_id:
                state.calls[call_id] = block
            yield block
        elif kind == "tool_result":
            call = state.calls.pop(string(data.get("tool_use_id")), None)
            path = call.target_path if call else None
            yield Block(
                "file_read" if path else "tool_result",
                text_parts(data.get("content")),
                "tool",
                target_path=path,
                tool_name=call.tool_name if call else None,
                args=call.args if call else None,
                is_error=data.get("is_error") is True,
            )


def read_turns(records: Iterable[dict | None]) -> Iterator[Turn | None]:
    states: dict[tuple[str, bool], SessionState] = {}
    for record in records:
        if record is None:
            for state in states.values():
                if (current := state.current) is not None:
                    yield replace(
                        current,
                        blocks=list(current.blocks),
                        usage=current.usage or estimated_usage(current.blocks),
                    )
            yield None
            continue
        if not matches(record):
            continue
        sidechain = record.get("isSidechain") is True
        session_id = (
            string(record.get("sessionId") or record.get("session_id")) or "default"
        )
        agent_id = string(record.get("agentId")) if sidechain else None
        if agent_id:
            session_id = f"{session_id}:{agent_id}"
        key = (session_id, sidechain)
        timestamp = string(record.get("timestamp"))
        if key not in states:
            states[key] = SessionState(Session(session_id, sidechain, timestamp))
        state = states[key]
        current = state.current
        kind = record["type"]
        message = obj(record.get("message"))

        if kind == "assistant":
            message_id = string(message.get("id"))
            if (
                current is None
                or not message_id
                or current.source_turn_id != message_id
            ):
                if current is not None:
                    current.usage = current.usage or estimated_usage(current.blocks)
                    yield current
                state.current = current = Turn(
                    state.session,
                    current.turn_index + 1 if current else 0,
                    "anthropic",
                    source_turn_id=message_id,
                    timestamp=timestamp,
                    model=string(message.get("model")),
                    is_compaction=state.compacted,
                    blocks=state.queued,
                )
                state.queued = []
                state.compacted = False
                state.calls.clear()
                record_inputs(current)
            if config := observation({**record, "cli_version": record.get("version")}):
                meta = current.meta or {}
                current.meta = {**meta, "config_v1": meta.get("config_v1", {}) | config}
            if current.usage is None:
                current.usage = _usage(message)
                cache = obj(obj(message.get("usage")).get("cache_creation"))
                long_write = number(cache.get("ephemeral_1h_input_tokens"))
                if current.usage is not None and long_write:
                    current.meta = {**(current.meta or {}), "cache_write_1h_tokens": long_write}
            current.blocks.extend(_blocks(message.get("content"), "assistant", state))
        elif kind == "user":
            for block in _blocks(message.get("content"), "user", state):
                if block.role == "tool" and current is not None:
                    current.blocks.append(block)
                else:
                    state.queued.append(block)
        elif current is None:
            state.compacted = True
        else:
            current.is_compaction = True

    for state in states.values():
        if state.current is not None:
            state.current.usage = state.current.usage or estimated_usage(
                state.current.blocks
            )
            yield state.current
