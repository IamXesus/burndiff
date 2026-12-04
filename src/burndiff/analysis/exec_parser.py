"""Statically recognize the literal tool calls used by Codex code-mode."""

import json
import re
import shlex
from dataclasses import dataclass

_JS_TOKEN = re.compile(
    r"""//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|`(?:\\.|[^`\\])*`"""
    r"|[\w$]+|\S",
    re.DOTALL,
)
_IDENTIFIER = re.compile(r"[a-zA-Z_$][\w$]*")
_PATCH_PATH = re.compile(r"^\*\*\* (?:Update|Add|Delete) File: (.+)$", re.MULTILINE)
_READ_TOOLS = {"read", "read_file", "view_file"}
_SHELL_READ = {
    "cat": {"-A", "-b", "-e", "-E", "-n", "-s", "-t", "-T", "-u", "-v"},
    "head": {"-q", "-v"},
    "tail": {"-q", "-v"},
    "nl": {"-ba", "-bt", "-bn"},
}
_PRINT_RANGE = re.compile(r"(?:\d+|\$)(?:,(?:\d+|\$))?p")
_OUTPUT_HEADER = re.compile(r"^(?:Final )?Output:[ \t]*\r?$", re.MULTILINE)
_EXIT_LINE = re.compile(r"^Process exited with code (-?\d+)[ \t]*\r?$", re.MULTILINE)


@dataclass(frozen=True)
class ParsedOp:
    tool_name: str
    target_path: str | None
    is_file_read: bool
    args_key: str
    preview: str


def normalize_mcp_name(name: str) -> str:
    if name.startswith("mcp__") and "__" in name[5:]:
        namespace, tool = name[5:].split("__", 1)
        if namespace.startswith("kandev"):
            tool = tool.removesuffix("_kandev")
        return f"{namespace}:{tool}"
    return name


def _read_path(words: list[str]) -> str | None:
    command, *args = words
    if command == "sed":
        if len(args) == 3 and args[0] == "-n" and _PRINT_RANGE.fullmatch(args[1]):
            return args[2] if not args[2].startswith("-") else None
        return None
    if command not in _SHELL_READ:
        return None

    while args and args[0].startswith("-"):
        option, *args = args
        if option == "--":
            break
        if option in _SHELL_READ[command]:
            continue
        if command in {"head", "tail"}:
            if re.fullmatch(r"-(?:[nc])?\d+", option):
                continue
            if option in {"-n", "-c"} and args and args[0].lstrip("+-").isdigit():
                args = args[1:]
                continue
        return None
    return args[0] if len(args) == 1 and args[0] != "-" else None


def parse_shell_cmd(cmd: str) -> ParsedOp:
    """Recognize a read of one literal path, including a downstream pipeline."""
    path = None
    cmd = cmd.strip()
    try:
        lexer = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        words = list(lexer)
    except ValueError:
        words = []
    if (
        words
        and "\n" not in cmd
        and not any(
            word.startswith(("&", ";", "<", ">", "(", ")", "||")) for word in words
        )
    ):
        end = words.index("|") if "|" in words else len(words)
        if end:
            path = _read_path(words[:end])
        if path and any(char in path for char in "$*`?[~"):
            path = None
    return ParsedOp("exec_command", path, bool(path), cmd, cmd)


def _literal(token: str) -> str | None:
    if token[:1] not in ('"', "'", "`") or len(token) < 2:
        return None
    if token[0] == '"':
        try:
            return json.loads(token)
        except ValueError:
            return None
    if token[0] == "`" and "${" in token:
        return None
    escapes = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f"}
    return re.sub(r"\\(.)", lambda match: escapes.get(match[1], match[1]), token[1:-1])


def _literal_fields(tokens: list[str]) -> dict[str, str]:
    if tokens[:1] != ["{"]:
        return {}
    fields = {}
    depth = 1
    for i, token in enumerate(tokens[1:], 1):
        if depth == 1 and tokens[i - 1] in ("{", ","):
            tail = tokens[i + 1 : i + 4]
            if (
                len(tail) == 3
                and tail[0] == ":"
                and tail[2] in (",", "}")
                and (value := _literal(tail[1])) is not None
            ):
                fields[_literal(token) or token] = value
        if token in ("{", "[", "("):
            depth += 1
        elif token in ("}", "]", ")"):
            depth -= 1
            if depth == 0:
                break
    return fields


def describe_call(name: str, args: object, args_key: str, preview: str) -> ParsedOp:
    """Derive detector metadata from the same tool shapes inside and outside exec."""
    name = normalize_mcp_name(name)
    fields = args if isinstance(args, dict) else {}
    short_name = name.rsplit(":", 1)[-1]
    if short_name == "exec_command" and isinstance(fields.get("cmd"), str):
        shell = parse_shell_cmd(fields["cmd"])
        key = json.dumps([fields.get("workdir"), shell.args_key], ensure_ascii=False)
        return ParsedOp(name, shell.target_path, shell.is_file_read, key, shell.preview)
    if short_name == "apply_patch" and isinstance(args, str):
        match = _PATCH_PATH.search(args)
        return ParsedOp(name, match[1] if match else None, False, args_key, preview)
    read = short_name.lower() in _READ_TOOLS
    path = None
    if read or short_name == "view_image":
        path = next(
            (
                fields[key]
                for key in (
                    "relative_path",
                    "Path",
                    "file_path",
                    "path",
                    "AbsolutePath",
                )
                if isinstance(fields.get(key), str) and fields[key]
            ),
            None,
        )
    return ParsedOp(name, path, read and bool(path), args_key, preview)


def parse_exec_js(code: str) -> list[ParsedOp]:
    """Return calls in source order. Strings and comments are opaque."""
    matches = [
        match
        for match in _JS_TOKEN.finditer(code)
        if not match[0].startswith(("//", "/*"))
    ]
    tokens = [match[0] for match in matches]
    openings = []
    closing = {}
    for i, token in enumerate(tokens):
        if token == "(":
            openings.append(i)
        elif token == ")" and openings:
            closing[openings.pop()] = i

    ops = []
    for i in range(len(tokens) - 3):
        owner, dot, member, opening = tokens[i : i + 4]
        if dot != "." or opening != "(" or i and tokens[i - 1] == ".":
            continue
        if owner == "ALL_TOOLS" and member == "filter":
            name = "exec:ALL_TOOLS"
        elif owner == "tools" and _IDENTIFIER.fullmatch(member):
            name = member
        else:
            continue
        end = closing.get(i + 3)
        if end is None:
            continue
        arguments = tokens[i + 4 : end]
        fields = _literal_fields(arguments)
        args = _literal(arguments[0]) if len(arguments) == 1 else fields
        key = json.dumps(arguments, ensure_ascii=False, separators=(",", ":"))
        preview = code[matches[i].start() : matches[end].end()]
        ops.append(describe_call(name, args, key, preview))
    return ops or [ParsedOp("exec", None, False, code, code)]


def _script_output(output: str) -> str:
    if output.startswith("Script completed"):
        parts = _OUTPUT_HEADER.split(output, maxsplit=1)
        return parts[1].lstrip() if len(parts) == 2 else ""
    return output


def _exit_status(output: object) -> bool | None:
    if isinstance(output, str):
        if output.startswith(("Chunk ID:", "Process exited with code ")):
            header = _OUTPUT_HEADER.split(output, maxsplit=1)[0]
            if match := _EXIT_LINE.search(header):
                return bool(match[1].lstrip("-").strip("0"))
        try:
            output = json.loads(output)
        except (ValueError, RecursionError):
            return None
    if isinstance(output, dict):
        code = output.get("exit_code")
        if type(code) is int:
            return code != 0
    return None


def is_exec_output_error(output: object) -> bool:
    """Inspect an execution envelope without treating stdout as status metadata."""
    if isinstance(output, str):
        output = output.strip()
        if output.startswith("Script failed"):
            return True
        output = _script_output(output)
    return _exit_status(output) is True


def ordered_exec_statuses(output: object, size: int) -> list[bool]:
    """Recognize one result envelope per operation in a batch."""
    if isinstance(output, str):
        output = _script_output(output.strip()).splitlines()
    if isinstance(output, list) and len(output) == size:
        statuses = [_exit_status(item) for item in output]
        if None not in statuses:
            return [status is True for status in statuses]
    return []
