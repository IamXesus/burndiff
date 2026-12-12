"""Recover request blocks from the redacted archives written by the proxy."""

import json
from collections import defaultdict, deque
from dataclasses import dataclass, field

from burndiff.importers.base import (
    content_blocks,
    obj,
    split_images,
    string,
    text_parts,
)
from burndiff.ir.models import Block
from burndiff.ir.scrub import content_text
from burndiff.ir.tokens import count_tokens

from .cache_diff import MESSAGE_KEYS, messages
from .exec_parser import (
    describe_call,
    is_exec_output_error,
    normalize_mcp_name,
    ordered_exec_statuses,
    parse_exec_js,
)

_SYSTEM_KEYS = {
    "openai_responses": "instructions",
    "anthropic": "system",
    "gemini": "systemInstruction",
}


def _array(value: object) -> list:
    return value if isinstance(value, list) else []


def _arguments(value: object) -> object:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except (ValueError, RecursionError):
            pass
    return value


type Calls = list[tuple[Block, bool]]


@dataclass
class PromptState:
    calls: dict[str, deque[Calls]] = field(default_factory=lambda: defaultdict(deque))
    offset: int = 0


@dataclass
class PromptPrefix:
    head: memoryview
    suffix: bytes
    history_start: int
    context: str

    @classmethod
    def from_request(
        cls, provider: str, request: dict, data: bytes
    ) -> "PromptPrefix | None":
        key = MESSAGE_KEYS.get(provider)
        if key is None or not isinstance(history := request.get(key), list):
            return None
        before = {name: value for name, value in request.items() if name < key}
        after = {name: value for name, value in request.items() if name > key}
        header = (
            content_text(before)[:-1] + ("," if before else "") + f'"{key}":['
        ).encode()
        suffix = ("]" + ("," if after else "") + content_text(after)[1:]).encode()
        end = len(data) - len(suffix)
        # Confirm where the top-level array ends, including for old archives.
        if (
            data.startswith(header)
            and data.endswith(suffix)
            and data[len(header) : end] == content_text(history)[1:-1].encode()
        ):
            context = content_text(
                [request.get("tools"), request.get(_SYSTEM_KEYS.get(provider, ""))]
            )
            return cls(memoryview(data)[:end], suffix, len(header), context)
        return None

    def _extend_envelope(self, provider: str, data: bytes) -> dict | None:
        """Verify a changed envelope against the canonical request minus old messages."""
        key = MESSAGE_KEYS[provider]
        marker = f'"{key}":['.encode()
        position = data.find(marker)
        start = position + len(marker)
        history = self.head[self.history_start :]
        if position < 0 or not data.startswith(history, start):
            return None
        end = start + len(history)
        if history and data[end : end + 1] != b"]":
            if data[end : end + 1] != b"," or data[end + 1 : end + 2] == b"]":
                return None
            end += 1
        fragment = data[:start] + data[end:]
        try:
            request = json.loads(fragment)
        except (ValueError, RecursionError):
            return None
        if not isinstance(request, dict):
            return None
        prefix = self.from_request(provider, request, fragment)
        if not prefix or prefix.history_start != start or prefix.context != self.context:
            return None
        self.history_start = start
        self.suffix = prefix.suffix
        self.head = memoryview(data)[: -len(self.suffix)]
        return {key: request[key]}

    def extend(self, provider: str, data: bytes) -> dict | None:
        end = len(data) - len(self.suffix)
        start = len(self.head)
        if end < start or not (
            data.startswith(self.head) and data.endswith(self.suffix)
        ):
            return self._extend_envelope(provider, data)
        if end == start:
            return {MESSAGE_KEYS[provider]: []}
        if start != self.history_start:
            if data[start : start + 1] != b",":
                return None
            start += 1
        try:
            tail = json.loads(b"[" + data[start:end] + b"]")
        except (ValueError, RecursionError):
            return None
        if not tail:
            return None
        self.head = memoryview(data)[:end]
        return {MESSAGE_KEYS[provider]: tail}


def call_blocks(name: object, args: object, *, custom: bool = False) -> Calls:
    tool = string(name)
    if custom and tool == "exec" and isinstance(args, str):
        ops = parse_exec_js(args)
        share, extra = divmod(count_tokens(args), len(ops))
        return [
            (
                Block(
                    "tool_call",
                    op.preview,
                    "assistant",
                    op.target_path,
                    op.tool_name,
                    op.args_key,
                    token_count=share + (i < extra),
                ),
                op.is_file_read,
            )
            for i, op in enumerate(ops)
        ]
    args = args if custom else _arguments(args)
    operation = describe_call(tool, args, content_text(args), "") if tool else None
    return [
        (
            Block(
                "tool_call",
                args,
                "assistant",
                operation.target_path if operation else None,
                operation.tool_name if operation else None,
                operation.args_key
                if operation
                and operation.tool_name.rsplit(":", 1)[-1] == "exec_command"
                else args,
            ),
            bool(operation and operation.is_file_read),
        )
    ]


def result_blocks(
    content: object, name: object, origins: Calls, error: bool, *, custom: bool = False
) -> tuple[list[Block], list[Block]]:
    text, images = split_images(content, "tool")
    text = text_parts(text)
    if not origins:
        entry = Block(
            "tool_result",
            text,
            "tool",
            tool_name=string(name),
            is_error=error or (custom and is_exec_output_error(text)),
        )
        return ([entry] if text != "" or not images else []), images

    exec_call = origins[0][0].token_count is not None
    tool = origins[0][0].tool_name or ""
    inspect_status = custom or exec_call or tool.rsplit(":", 1)[-1] == "exec_command"
    output = content_text(text)
    size = len(origins)
    share, extra = divmod(count_tokens(output) if output and exec_call else 0, size)
    length, remainder = divmod(len(output), size)
    # Only propagate a batch failure to a call if the result identifies that operation.
    statuses = ordered_exec_statuses(text, size) if size > 1 else []
    envelope_error = error or (inspect_status and is_exec_output_error(text))
    unmapped_error = size > 1 and envelope_error and not any(statuses)
    blocks = []
    start = 0
    for i, (origin, read) in enumerate(origins):
        stop = start + length + (i < remainder)
        failure = envelope_error if size == 1 else bool(statuses and statuses[i])
        ambiguous_error = unmapped_error and i == 0
        blocks.append(
            Block(
                "file_read" if read else "tool_result",
                text
                if size == 1
                else text[i]
                if statuses and isinstance(text, list)
                else output[start:stop],
                "tool",
                origin.target_path,
                origin.tool_name,
                None if ambiguous_error else origin.args,
                failure or ambiguous_error,
                share + (i < extra) if exec_call else None,
            )
        )
        start = stop
    return blocks, images


def _schema(tool: object) -> Block:
    declaration = obj(obj(tool).get("function")) or obj(tool)
    name = string(declaration.get("name")) or string(declaration.get("type"))
    return Block(
        "tool_schema", tool, tool_name=normalize_mcp_name(name) if name else None
    )


def response_context(entry: dict) -> list[Block] | None:
    match entry.get("type"):
        case "reasoning":
            summary = entry.get("summary") or entry.get("content") or ""
            return content_blocks("thinking", summary, "assistant")
        case "additional_tools":
            schemas = entry.get("tools", entry.get("tool_schema", entry))
            return (
                [_schema(tool) for tool in schemas]
                if isinstance(schemas, list)
                else [_schema(schemas)]
            )
    return None


def prompt_blocks(
    provider: str, request: dict, *, state: PromptState | None = None
) -> list[tuple[tuple, Block]]:
    """Extract positioned text plus tool calls, results and declarations."""
    if provider not in MESSAGE_KEYS:
        return []
    blocks = []
    if state is None:
        state = PromptState()

    def call(
        position: tuple,
        name: object,
        args: object,
        call_id: object,
        *,
        custom: bool = False,
    ) -> None:
        entries = call_blocks(name, args, custom=custom)
        identity = string(call_id)
        if key := identity or string(name):
            state.calls[key].append(entries)
        at = ("call", identity) if identity else position
        for i, (entry, _) in enumerate(entries):
            blocks.append(((*at, i) if entry.token_count is not None else at, entry))

    def result(
        position: tuple,
        content: object,
        name: object,
        call_id: object,
        error: bool,
        *,
        custom: bool = False,
    ) -> None:
        identity = string(call_id)
        key = identity or string(name) or ""
        pending = state.calls.get(key)
        origins = pending.popleft() if pending else []
        if pending is not None and not pending:
            del state.calls[key]
        entries, images = result_blocks(content, name, origins, error, custom=custom)
        at = ("result", identity) if identity else position
        for i, entry in enumerate(entries):
            if origins and (entry.args is not None or entry.token_count is None):
                origins[i][0].is_error |= entry.is_error
            blocks.append(((*at, i) if entry.token_count is not None else at, entry))
        blocks.extend(((*at, "img", i), image) for i, image in enumerate(images))

    for wrapper in _array(request.get("tools")):
        declarations = _array(obj(wrapper).get("functionDeclarations"))
        for tool in declarations or [wrapper]:
            # Declaration order can change independently of its lifetime.
            schema = _schema(tool)
            blocks.append((("schema", schema.tool_name), schema))

    system = request.get(_SYSTEM_KEYS.get(provider, ""))
    if system is not None:
        for i, block in enumerate(content_blocks("msg", system, "system")):
            blocks.append((("system", i), block))

    history = messages(provider, request)
    for index, message in enumerate(history, state.offset):
        entry = obj(message)
        role = string(entry.get("role"))
        kind = entry.get("type")
        position = ("message", index)

        context = response_context(entry)
        if context is not None:
            for i, block in enumerate(context):
                at = (
                    ("schema", block.tool_name)
                    if block.kind == "tool_schema"
                    else (*position, i)
                )
                blocks.append((at, block))
            continue
        if kind in ("function_call", "custom_tool_call"):
            call(
                position,
                entry.get("name"),
                entry.get("arguments", entry.get("input")),
                entry.get("call_id"),
                custom=kind == "custom_tool_call",
            )
            continue
        if kind in ("function_call_output", "custom_tool_call_output"):
            result(
                position,
                entry.get("output"),
                entry.get("name"),
                entry.get("call_id"),
                entry.get("is_error") is True or entry.get("success") is False,
                custom=kind == "custom_tool_call_output",
            )
            continue

        content = entry.get("content", entry.get("parts", None if entry else message))
        if role in ("tool", "function"):
            result(
                position,
                content,
                entry.get("name"),
                entry.get("tool_call_id"),
                entry.get("is_error") is True,
            )
            continue

        for offset, raw in enumerate(_array(entry.get("tool_calls"))):
            function = obj(obj(raw).get("function"))
            call(
                (*position, "call", offset),
                function.get("name"),
                function.get("arguments"),
                obj(raw).get("id"),
            )
        if function := obj(entry.get("function_call")):
            call(
                (*position, "call"),
                function.get("name"),
                function.get("arguments"),
                None,
            )

        # A structured message with calls and no content has no separate text block.
        parts = content if isinstance(content, list) else [content]
        for offset, part in enumerate(parts):
            at = (*position, offset)
            data = obj(part)
            if data.get("type") == "tool_use":
                call(at, data.get("name"), data.get("input"), data.get("id"))
            elif data.get("type") == "tool_result":
                result(
                    at,
                    data.get("content"),
                    None,
                    data.get("tool_use_id"),
                    data.get("is_error") is True,
                )
            elif function := obj(data.get("functionCall")):
                call(at, function.get("name"), function.get("args"), function.get("id"))
            elif response := obj(data.get("functionResponse")):
                output = response.get("response")
                result(
                    at,
                    output,
                    response.get("name"),
                    response.get("id"),
                    "error" in obj(output),
                )
            elif part is not None:
                text, images = split_images(part, role)
                if text != "" or not images:
                    blocks.append((at, Block("msg", obj(text).get("text", text), role)))
                blocks.extend(
                    ((*at, "img", i), image) for i, image in enumerate(images)
                )

    state.offset += len(history)
    return blocks
