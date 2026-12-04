"""Classify captured requests from provider identities and Kandev workflow prompts."""

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from burndiff.analysis.cache_diff import MESSAGE_KEYS, messages

from .scrub import REDACTED, content_text

_TASK = re.compile(r"^[ \t]*Kandev Task ID:[ \t]*([\w-]+)", re.MULTILINE)
_SESSION = re.compile(r"^[ \t]*Kandev Session ID:[ \t]*([\w-]+)", re.MULTILINE)
_SYSTEM_END = re.compile(r"</kandev-system>", re.IGNORECASE)
_WORKFLOW_END = re.compile(r"<!--\s*/workflow-instructions\s*-->", re.IGNORECASE)
_HEADING = re.compile(
    r"^\s*\[(SPEC|PLAN REVIEW|ORCHESTRATOR|WORK|REVIEW|TEST\s*&\s*QA|TEST|QA|"
    r"PRODUCTION|QUICK CHAT|QUICK-CHAT)(?=\s+[-—–]|\])[^\]\n]*\]\s*",
    re.IGNORECASE,
)
_TITLE_TOOLS = {
    "set_task_title_kandev",
    "update_task_kandev",
    "list_related_tasks_kandev",
}
_CODE_CALL = re.compile(
    r"\b(?:tools\.)?(?:mcp__kandev__)?(set_task_title_kandev|update_task_kandev|"
    r"list_related_tasks_kandev)\s*\(\s*(?:\{([^{}]*)\})?\s*\)"
)
_CODE_FIELD = re.compile(
    r"""(?:^|,)\s*["']?(task_id|title)["']?\s*:\s*("(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*')"""
)


def identity(value: object) -> str | None:
    if isinstance(value, str) and value.strip() and REDACTED not in value:
        return value.strip()
    return None


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", errors="replace")).hexdigest()


def explicit_run_key(tags: Mapping[str, str]) -> str:
    return digest(
        content_text({key: value for key, value in tags.items() if key != "session"})
    )


def _text(value: object) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        return "\n".join(
            part["text"]
            for part in value
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    return ""


def _opening(text: str) -> str | None:
    if system := _SYSTEM_END.search(text):
        after_system = text[system.end() :].lstrip()
        if _HEADING.match(after_system):
            return after_system
    if workflow := _WORKFLOW_END.search(text):
        return text[workflow.end() :].lstrip()
    return after_system if system else None


def detect_stage(user_messages: Iterable[str]) -> str | None:
    for text in user_messages:
        opening = _opening(text)
        if opening is None and not (_TASK.search(text) or _SESSION.search(text)):
            continue
        if heading := _HEADING.match(opening if opening is not None else text):
            name = heading[1].lower().replace(" ", "-")
            return "qa" if name in {"test", "test-&-qa"} else name
        return None
    return None


def _object(value: object) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, str):
        try:
            decoded = json.loads(value)
        except (ValueError, RecursionError):
            return {}
        return decoded if isinstance(decoded, dict) else {}
    return {}


def _title(value: object) -> str | None:
    if isinstance(value, str):
        line = value.strip().split("\n", 1)[0].strip("# \t")
        if line and not line.startswith(("<", "[")):
            return line[:200]
    return None


def _related_titles(output: object, task_id: str) -> Iterable[str]:
    if isinstance(output, str):
        try:
            output = json.loads(output)
        except (ValueError, RecursionError):
            return
    if isinstance(output, list):
        for item in output:
            yield from _related_titles(item, task_id)
    elif isinstance(output, dict):
        if task_id in (output.get("id"), output.get("task_id")) and (
            title := _title(output.get("title", output.get("name")))
        ):
            yield title
        for key in (
            "task",
            "tasks",
            "related_tasks",
            "parent",
            "children",
            "siblings",
            "blockers",
            "blocked_tasks",
            "structuredContent",
            "content",
            "text",
        ):
            value = output.get(key)
            if isinstance(value, (str, list, dict)):
                yield from _related_titles(value, task_id)


def extract_kandev_meta(
    text: str, tool_calls: Iterable[dict], *, task_id: str | None = None
) -> dict:
    task = _TASK.search(text)
    session = _SESSION.search(text)
    meta = {}
    if session:
        meta["kandev_session_id"] = session[1]
    task_id = task[1] if task else task_id
    if task_id:
        meta["kandev_task_id"] = task_id
        for message in text.split("\x00"):
            if not _TASK.search(message):
                continue
            opening = _opening(message)
            if opening is None:
                continue
            if heading := _HEADING.match(opening):
                opening = opening[heading.end() :]
            if title := _title(opening):
                meta.update(label=title, label_priority=1)
                break

    listed_calls = set()
    for call in tool_calls:
        name = call.get("name")
        if isinstance(name, str) and (
            name in _TITLE_TOOLS or name.startswith("mcp__kandev__")
        ):
            name = name.removeprefix("mcp__kandev__")
            args = _object(call.get("arguments", call.get("input")))
            if name in {"set_task_title_kandev", "update_task_kandev"}:
                if args.get("task_id") in (None, "self", task_id) and (
                    title := _title(args.get("title"))
                ):
                    meta.update(label=title, label_priority=3)
            elif name == "list_related_tasks_kandev" and isinstance(
                call.get("call_id"), str
            ):
                listed_calls.add(call["call_id"])
        elif call.get("type") == "custom_tool_call" and name == "exec":
            code = call.get("input")
            if not isinstance(code, str):
                continue
            for match in _CODE_CALL.finditer(code):
                if match[1] == "list_related_tasks_kandev":
                    if isinstance(call.get("call_id"), str):
                        listed_calls.add(call["call_id"])
                    continue
                fields = {
                    field[1]: field[2][1:-1]
                    for field in _CODE_FIELD.finditer(match[2] or "")
                }
                if fields.get("task_id") in (None, "self", task_id) and (
                    title := _title(fields.get("title"))
                ):
                    meta.update(label=title, label_priority=3)
        elif (
            task_id
            and isinstance(call.get("call_id"), str)
            and call["call_id"] in listed_calls
            and call.get("type") in {"function_call_output", "custom_tool_call_output"}
            and meta.get("label_priority", 0) < 3
        ):
            for title in _related_titles(call.get("output"), task_id):
                meta.update(label=title, label_priority=2)
    return meta


@dataclass(frozen=True)
class Classification:
    run_key: str
    run_kind: str
    session_key: str | None
    stage: str | None
    label: str
    label_priority: int = 0
    kandev_task_id: str | None = None
    kandev_session_id: str | None = None
    previous_response_id: str | None = None
    is_single_turn: bool = False
    input_length: int | None = None
    has_compaction_item: bool = False


def classify_proxy_request(
    provider: str, request: dict, explicit_tags: Mapping[str, str]
) -> Classification:
    raw_history = (
        request.get(MESSAGE_KEYS[provider]) if provider in MESSAGE_KEYS else None
    )
    history = messages(provider, request) if provider in MESSAGE_KEYS else []
    user_messages = [
        _text(item.get("content", item.get("parts")))
        for item in history
        if isinstance(item, dict) and item.get("role") == "user"
    ]
    meta = extract_kandev_meta(
        "\n\x00\n".join(user_messages),
        (item for item in history if isinstance(item, dict)),
    )
    task_id = meta.get("kandev_task_id")
    kandev_session = meta.get("kandev_session_id")
    client = _object(request.get("client_metadata"))
    prompt_key = identity(request.get("prompt_cache_key"))
    stable = next(
        (
            (kind, value)
            for kind, raw in (
                ("pck", prompt_key),
                ("session", client.get("session_id")),
                ("thread", client.get("thread_id")),
                ("thread", request.get("thread_id")),
                ("session", request.get("session_id")),
                ("conversation", request.get("conversation_id")),
                ("kandev", kandev_session),
            )
            if (value := identity(raw))
        ),
        None,
    )
    stage = explicit_tags.get("stage") or detect_stage(user_messages)
    model = identity(request.get("model")) or "unknown"
    tagged = {"run", "flow", "ver"} & explicit_tags.keys() or (
        "stage" in explicit_tags and not task_id and not stable
    )
    if tagged:
        run_key, run_kind = explicit_run_key(explicit_tags), "tagged"
        label, priority = explicit_tags.get("run", "default"), 0
    elif task_id:
        run_key, run_kind = f"kandev:{task_id}", "kandev"
        label, priority = meta.get("label", run_key), meta.get("label_priority", 0)
    elif stable:
        run_key, run_kind = f"thread:{stable[1]}", "thread"
        label, priority = meta.get("label", run_key), meta.get("label_priority", 0)
    else:
        run_key, run_kind = f"bg:{provider}:{model}", "background"
        label, priority = run_key, 0

    session_key = None
    if session := explicit_tags.get("session"):
        session_key = "tag:" + digest(session)
    elif stable:
        session_key = f"{stable[0]}:{stable[1]}"
    return Classification(
        run_key,
        run_kind,
        session_key,
        stage,
        label,
        priority,
        task_id,
        kandev_session,
        identity(request.get("previous_response_id"))
        if provider == "openai_responses"
        else None,
        run_kind == "background" and session_key is None and len(user_messages) <= 1,
        len(history) if isinstance(raw_history, (list, str)) else None,
        any(
            isinstance(item, dict) and item.get("type") == "compaction"
            for item in history
        ),
    )
