"""Recover request blocks from the redacted archives written by the proxy."""

import json
from collections import defaultdict, deque

from burndiff.importers.base import obj, string, text_parts, tool_details
from burndiff.ir.models import Block

from .cache_diff import MESSAGE_KEYS, messages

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


def prompt_blocks(provider: str, request: dict) -> list[tuple[tuple, Block]]:
    """Extract positioned text plus tool calls, results and declarations."""
    if provider not in MESSAGE_KEYS:
        return []
    blocks = []
    calls: dict[str, deque[Block]] = defaultdict(deque)

    def call(position: tuple, name: object, args: object, call_id: object) -> None:
        args = _arguments(args)
        name, path = tool_details(name, args)
        entry = Block("tool_call", args, "assistant", path, name, args)
        identity = string(call_id)
        if key := identity or name:
            calls[key].append(entry)
        blocks.append((("call", identity) if identity else position, entry))

    def result(
        position: tuple, content: object, name: object, call_id: object, error: bool
    ) -> None:
        identity = string(call_id)
        pending = calls.get(identity or string(name) or "")
        origin = pending.popleft() if pending else None
        if origin is not None:
            origin.is_error |= error
        path = origin.target_path if origin else None
        entry = Block(
            "file_read" if path else "tool_result",
            text_parts(content),
            "tool",
            path,
            origin.tool_name if origin else string(name),
            is_error=error,
        )
        blocks.append((("result", identity) if identity else position, entry))

    for wrapper in _array(request.get("tools")):
        declarations = _array(obj(wrapper).get("functionDeclarations"))
        for tool in declarations or [wrapper]:
            declaration = obj(obj(tool).get("function")) or obj(tool)
            name = string(declaration.get("name")) or string(declaration.get("type"))
            # Declaration order can change independently of its lifetime.
            blocks.append(
                (("schema", name), Block("tool_schema", tool, tool_name=name))
            )

    system = request.get(_SYSTEM_KEYS.get(provider, ""))
    if system is not None:
        blocks.append((("system",), Block("msg", text_parts(system), "system")))

    for index, message in enumerate(messages(provider, request)):
        entry = obj(message)
        role = string(entry.get("role"))
        kind = entry.get("type")
        position = ("message", index)

        if kind in ("function_call", "custom_tool_call"):
            call(
                position,
                entry.get("name"),
                entry.get("arguments", entry.get("input")),
                entry.get("call_id"),
            )
            continue
        if kind in ("function_call_output", "custom_tool_call_output"):
            result(
                position,
                entry.get("output"),
                entry.get("name"),
                entry.get("call_id"),
                entry.get("is_error") is True or entry.get("success") is False,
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
                blocks.append((at, Block("msg", data.get("text", part), role)))

    return blocks
