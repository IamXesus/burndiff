"""Bounded observations from a transcript or a single redacted request."""

import json
import re

from .classify import digest, identity
from .models import Turn
from .scrub import content_text, scrub_text

_HASH = r"[0-9a-f]{24}"
_FIELDS = {
    "project": rf"(?:repo|cwd)-{_HASH}",
    "client": r"v?\d{1,5}\.\d{1,5}\.\d{1,5}(?:-(?:alpha|beta|rc|dev)[.-]?\d{0,6})?",
    "revision": r"[0-9a-fA-F]{7,40}|[0-9a-fA-F]{64}",
    "instructions": _HASH,
    "skills": _HASH,
    "schemas": _HASH,
}
EFFORTS = {"none", "minimal", "low", "medium", "high", "xhigh", "max", "ultra"}
CONFIG_SQL = """
    json_extract(t.meta_json, '$.config_v1') AS config_v1,
    json_extract(t.meta_json, '$.reasoning_effort') AS effort
"""


def validated(value: object) -> dict[str, str]:
    if not isinstance(value, dict):
        return {}
    return {
        key: item
        for key, pattern in _FIELDS.items()
        if isinstance(item := value.get(key), str)
        and re.fullmatch(pattern, item, re.ASCII)
    }


def fingerprint(value: object) -> str:
    return digest(content_text(value))[:24]


def message_category(role: str | None, text: str) -> str:
    header = text.lstrip()[:48].lower()
    if header.startswith(("<skill>", "<skills_instructions>", "# skill.md\n")):
        return "skills"
    if role in ("developer", "system") or header.startswith(
        ("# agents.md instructions", "<instructions>", "# agents.md\n")
    ):
        return "instructions"
    return "messages"


def record_inputs(turn: Turn) -> None:
    config = dict((turn.meta or {}).get("config_v1", {}))
    for block in turn.blocks:
        if block.kind == "tool_schema":
            key = "schemas"
        elif (
            block.kind == "msg"
            and block.role in ("user", "system", "developer")
            and isinstance(block.content, str)
        ):
            key = message_category(block.role, block.content)
            if key == "messages":
                continue
        else:
            continue
        config[key] = fingerprint([config.get(key), fingerprint(block.content)])
    if config:
        turn.meta = {**(turn.meta or {}), "config_v1": config}


def observation(data: dict, *, transcript: bool = True) -> dict[str, str]:
    fields = {}
    if transcript:
        git = data.get("git") if isinstance(data.get("git"), dict) else {}
        remote = identity(git.get("repository_url"))
        cwd = identity(data.get("cwd"))
        if remote:
            address = (
                re.split(r"[?#]", remote, maxsplit=1)[0]
                .split("://")[-1]
                .rsplit("@", 1)[-1]
            )
            if address:
                fields["project"] = "repo-" + fingerprint(address)
        elif cwd:
            fields["project"] = "cwd-" + fingerprint(cwd)
        fields["client"] = data.get("cli_version")
        fields["revision"] = git.get("commit_hash") or data.get("gitCommit")
    instructions = {
        key: data[key]
        for key in (
            "instructions",
            "base_instructions",
            "developer_instructions",
            "user_instructions",
            "system",
            "systemInstruction",
        )
        if data.get(key)
    }
    if instructions:
        fields["instructions"] = fingerprint(instructions)
    container = data.get("container")
    skills = data.get(
        "skills", container.get("skills") if isinstance(container, dict) else None
    )
    schemas = data.get("tools", data.get("dynamic_tools", data.get("tool_schema")))
    for key, value in (("skills", skills), ("schemas", schemas)):
        if isinstance(value, (list, dict)):
            fields[key] = fingerprint(value)
    messages = data.get("messages", data.get("input"))
    if not transcript and isinstance(messages, list):
        for item in messages:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "additional_tools":
                tools = item.get("tools", item.get("tool_schema"))
                if isinstance(tools, (list, dict)):
                    fields["schemas"] = fingerprint(
                        [fields.get("schemas"), fingerprint(tools)]
                    )
            role = item.get("role")
            if role not in ("system", "developer", "user"):
                continue
            content = item.get("content")
            for part in content if isinstance(content, list) else [content]:
                text = part.get("text") if isinstance(part, dict) else part
                if (
                    isinstance(text, str)
                    and (key := message_category(role, text)) != "messages"
                ):
                    fields[key] = fingerprint([fields.get(key), fingerprint(text)])
    return validated(fields)


def _recorded(row) -> dict:
    raw = row["config_v1"]
    if isinstance(raw, str) and len(raw) <= 512:
        try:
            return validated(json.loads(raw))
        except ValueError:
            pass
    return {}


def snapshot(row, copy=None) -> dict:
    fields = _recorded(row)
    if copy is not None:
        fields = _recorded(copy) | fields
    model = row["model"] or (copy["model"] if copy else None)
    if not (
        isinstance(model, str)
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,79}", model)
        and scrub_text(model) == model
        and model != "unknown"
    ):
        model = None
    effort = row["effort"] or (copy["effort"] if copy else None)
    if effort not in EFFORTS:
        effort = None
    config = {key: value for key, value in fields.items() if key != "project"}
    return {
        **fields,
        "model": model,
        "effort": effort,
        "config": fingerprint([config, model, effort]) if config or effort else None,
    }
