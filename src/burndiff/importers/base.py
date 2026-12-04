"""Read JSONL incrementally and persist model calls in bounded batches."""

import hashlib
import json
import os
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import BinaryIO, cast

from burndiff.analysis.cache_diff import PreviousCall, analyze_cache
from burndiff.analysis.pricing import cost_usd, load_pricing
from burndiff.ir.classify import detect_stage, extract_kandev_meta
from burndiff.ir.models import Block, Turn, Usage
from burndiff.ir.repo import Repository
from burndiff.ir.scrub import content_text, scrub
from burndiff.ir.tokens import (
    IMAGE_DATA_URI,
    base64_bytes,
    count_tokens,
    estimate_image_tokens,
)


class Format(StrEnum):
    AUTO = "auto"
    ANTIGRAVITY = "antigravity"
    CLAUDE = "claude"
    CODEX = "codex"


@dataclass(frozen=True)
class ImportResult:
    run_id: int
    source: Format
    warnings: int
    already_imported: bool = False
    tags_updated: bool = False


class ImportError(ValueError):
    pass


def obj(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def string(value: object) -> str | None:
    if isinstance(value, str) and value:
        return value.encode("utf-8", errors="replace").decode()
    return None


def number(value: object) -> int | None:
    # Leave room for summing the three disjoint parts of a provider's input count.
    if type(value) is int and 0 <= value <= (2**63 - 1) // 3:
        return value
    return None


def estimated_usage(blocks: list[Block]) -> Usage:
    input_tokens = 0
    output_tokens = 0
    for block in blocks:
        count = block.token_count
        if count is None:
            count = (
                count_tokens(block.content)
                if isinstance(block.content, str) and block.content
                else 0
            )
        if block.role == "assistant":
            output_tokens += count
        else:
            input_tokens += count
    return Usage(input_tokens, output_tokens, source="estimated")


def text_parts(value: object) -> object:
    if isinstance(value, list) and all(
        isinstance(obj(part).get("text"), str) for part in value
    ):
        return "\n".join(part["text"] for part in value)
    return value


def split_images(value: object, role: str | None) -> tuple[object, list[Block]]:
    """Split vision inputs from text, retaining a compact identity for history replay."""
    images = []
    removed = object()

    def image(source: str, byte_len: int) -> None:
        digest = hashlib.sha256(source.encode("utf-8", errors="replace")).hexdigest()
        images.append(
            Block(
                "image",
                f"Image ({byte_len} bytes, sha256 {digest})",
                role,
                token_count=estimate_image_tokens(byte_len),
            )
        )

    def strip(item: object) -> object:
        if isinstance(item, str):

            def replace(match):
                image(match[0], base64_bytes(match["data"]))
                return ""

            cleaned = IMAGE_DATA_URI.sub(replace, item)
            return removed if item and not cleaned else cleaned
        if isinstance(item, list):
            return [cleaned for part in item if (cleaned := strip(part)) is not removed]
        if isinstance(item, dict):
            inline = obj(item.get("inlineData", item.get("inline_data")))
            url = item.get("image_url")
            source = obj(item.get("source")) if item.get("type") == "image" else {}
            if inline and str(
                inline.get("mimeType", inline.get("mime_type", ""))
            ).startswith("image/"):
                data = string(inline.get("data")) or ""
                image(data, base64_bytes(data))
                return removed
            if item.get("type") in ("input_image", "image_url", "image") or isinstance(
                url, (str, dict)
            ):
                data = string(source.get("data"))
                locator = (
                    string(url)
                    or string(obj(url).get("url"))
                    or string(source.get("url"))
                )
                locator = data or locator or content_text(item)
                byte_len = base64_bytes(data) if data else 0
                if locator.startswith("data:") and ";base64," in locator:
                    byte_len = base64_bytes(locator.split(";base64,", 1)[1])
                image(locator, byte_len)
                return removed
            cleaned = {
                key: value
                for key, part in item.items()
                if (value := strip(part)) is not removed
            }
            if "text" in item and "text" not in cleaned:
                # Drop the vision-only text part, including its type wrapper.
                return removed
            return cleaned
        return item

    text = strip(value)
    return ("" if text is removed else text), images


def content_blocks(kind: str, value: object, role: str | None) -> list[Block]:
    text, images = split_images(value, role)
    text = text_parts(text)
    blocks = [Block(kind, text, role)] if text != "" or not images else []
    return blocks + images


def tool_details(name: object, args: object) -> tuple[str | None, str | None]:
    tool_name = string(name)
    if tool_name and tool_name.lower() in {"read", "read_file", "view_file"}:
        fields = obj(args)
        for key in ("Path", "file_path", "path", "AbsolutePath"):
            path = string(fields.get(key))
            if path:
                return tool_name, path
    return tool_name, None


def parse_line(line: bytes) -> dict | None:
    try:
        record = json.loads(line.decode("utf-8"))
    except (ValueError, RecursionError):
        return None
    return record if isinstance(record, dict) else None


def _signature(record: dict) -> Format | None:
    from . import antigravity, claude_code, codex

    for source, matches in (
        (Format.ANTIGRAVITY, antigravity.matches),
        (Format.CODEX, codex.matches),
        (Format.CLAUDE, claude_code.matches),
    ):
        if matches(record):
            return source
    return None


def _fingerprint(stream: BinaryIO, source: Format) -> tuple[Format, str, set[int]]:
    from .codex import modern_total

    digest = hashlib.sha256()
    modern_totals = set()
    for line in stream:
        digest.update(line)
        if not line.endswith(b"\n"):
            break
        record = None
        if source is Format.AUTO:
            record = parse_line(line)
            if record is not None:
                source = _signature(record) or Format.AUTO
        if source is Format.CODEX and b'"token_usage_record"' in line:
            total = modern_total(record or parse_line(line) or {})
            if total is not None:
                modern_totals.add(total)
    if source is Format.AUTO:
        raise ImportError("Could not detect the transcript format. Specify --format.")
    return source, digest.hexdigest(), modern_totals


class JsonlRecords:
    def __init__(self, stream: BinaryIO, *, stop_at: int | None = None):
        self.stream = stream
        self.stop_at = stop_at
        self.warnings = 0
        self.bytes_read = stream.tell()

    def lines(self) -> Iterator[bytes]:
        while self.stop_at is None or self.bytes_read < self.stop_at:
            remaining = -1 if self.stop_at is None else self.stop_at - self.bytes_read
            line = self.stream.readline(remaining)
            if not line.endswith(b"\n"):
                return
            self.bytes_read += len(line)
            yield line

    def __iter__(self) -> Iterator[dict]:
        for line in self.lines():
            if line.isspace():
                continue
            record = parse_line(line)
            if record is None:
                self.warnings += 1
            else:
                yield record


def read_turns(
    records: Iterable[dict | None], source: Format, path: Path, modern_totals: set[int]
) -> Iterator[Turn | None]:
    from . import antigravity, claude_code, codex

    if source is Format.ANTIGRAVITY:
        return antigravity.read_turns(records, antigravity.conversation_id(path))
    if source is Format.CODEX:
        return codex.read_turns(records, modern_totals)
    return claude_code.read_turns(records)


def transcript_tags(turn: Turn, tags: dict, label_priority: int) -> int:
    messages = [
        block.content
        for block in turn.blocks
        if block.role == "user" and isinstance(block.content, str)
    ]
    calls = (
        {
            "name": name.replace("mcp_kandev_", "mcp__kandev__", 1)
            if name.startswith("mcp_kandev_")
            else name,
            "arguments": block.args,
        }
        for block in turn.blocks
        if block.kind == "tool_call" and (name := block.tool_name)
    )
    meta = extract_kandev_meta(
        "\n\x00\n".join(messages), calls, task_id=tags.get("kandev_task_id")
    )
    for key in ("kandev_task_id", "kandev_session_id"):
        if value := meta.get(key):
            tags.setdefault(key, value)
    if stage := detect_stage(messages):
        tags["stage"] = stage
    if (
        priority := meta.get("label_priority", 0)
    ) >= label_priority and "label" in meta:
        tags["task_title"] = meta["label"]
        label_priority = priority
    if tags:
        turn.meta = {**(turn.meta or {}), "tags": dict(tags)}
    return label_priority


def transcript_run_meta(tags: dict) -> dict:
    meta = {"tags": dict(tags)} if tags else {}
    if task_id := tags.get("kandev_task_id"):
        meta.update(kandev_task_id=task_id, run_kind="kandev")
    return meta


def import_file(
    repo: Repository,
    path: Path,
    source: Format = Format.AUTO,
    *,
    prefer_full: bool = False,
    tags: Mapping[str, str] | None = None,
) -> ImportResult:
    cleaned = {}
    for name, value in (tags or {}).items():
        if not value.strip():
            raise ImportError(f"--{name} must not be empty.")
        cleaned[name] = value.strip()
    cleaned = cast(dict[str, str], scrub(cleaned))

    if prefer_full and source in (Format.AUTO, Format.ANTIGRAVITY):
        sibling = path.with_name("transcript_full.jsonl")
        if path.name == "transcript.jsonl" and sibling.is_file():
            path = sibling

    with path.open("rb") as stream:
        before = os.fstat(stream.fileno())
        source, digest, modern_totals = _fingerprint(stream, source)
        _check_unchanged(stream, before)
        run = repo.upsert_run(source.value, digest, cleaned.get("run") or path.name)
        if run["completed_at"] is not None:
            updated = _update_tags(repo, run["id"], cleaned) if cleaned else False
            return ImportResult(
                run["id"],
                source,
                run["warning_count"],
                already_imported=True,
                tags_updated=updated,
            )

        catalog = load_pricing()
        stream.seek(0)
        records = JsonlRecords(stream)
        batch = []
        batch_start = 0
        previous_calls = {}
        tags = {}
        label_priority = 0
        for turn in read_turns(records, source, path, modern_totals):
            assert turn is not None and turn.usage is not None
            label_priority = transcript_tags(turn, tags, label_priority)
            if "stage" in cleaned and tags:
                turn.meta["tags"]["stage"] = cleaned["stage"]
            turn.cost_usd = cost_usd(
                turn.model,
                turn.usage,
                (turn.meta or {}).get("cache_write_1h_tokens", 0),
                catalog,
            )
            key = (turn.session.source_session_id, turn.session.is_sidechain)
            if previous := previous_calls.get(key):
                analyze_cache(turn, previous, catalog=catalog)
            previous_calls[key] = PreviousCall(
                turn.usage, turn.timestamp, is_compaction=turn.is_compaction
            )
            batch.append(turn)
            if len(batch) >= 16 or records.bytes_read - batch_start >= 4 * 1024 * 1024:
                _check_unchanged(stream, before)
                repo.write_turns(run["id"], batch)
                batch.clear()
                batch_start = records.bytes_read
        _check_unchanged(stream, before)
        if batch:
            repo.write_turns(run["id"], batch)
        if tags:
            with repo.conn:
                repo.conn.execute(
                    "UPDATE runs SET meta_json = json_patch(COALESCE(meta_json, '{}'), ?) WHERE id = ?",
                    (
                        content_text(scrub(transcript_run_meta(tags))),
                        run["id"],
                    ),
                )
                if not cleaned.get("run") and (title := tags.get("task_title")):
                    repo.upgrade_run_label(run["id"], title, label_priority)
        if cleaned:
            _update_tags(repo, run["id"], cleaned)
        repo.complete_run(run["id"], records.warnings)
        return ImportResult(run["id"], source, records.warnings)


def _update_tags(repo: Repository, run_id: int, tags: dict[str, str]) -> bool:
    with repo.conn:
        patched = content_text({"tags": tags})
        label = tags.get("run")
        changed = (
            repo.conn.execute(
                """
            UPDATE runs
            SET meta_json = json_patch(COALESCE(meta_json, '{}'), ?),
                label = COALESCE(?, label)
            WHERE id = ? AND (
                meta_json IS NOT json_patch(COALESCE(meta_json, '{}'), ?)
                OR label IS NOT COALESCE(?, label)
            )
            """,
                (patched, label, run_id, patched, label),
            ).rowcount
            != 0
        )
        if stage := tags.get("stage"):
            # Explicit retagging also overrides stages detected in transcript messages.
            changed |= bool(repo.conn.execute(
                """
                UPDATE turns SET meta_json = json_set(meta_json, '$.tags.stage', ?)
                WHERE session_id IN (SELECT id FROM sessions WHERE run_id = ?)
                  AND json_extract(meta_json, '$.tags.stage') IS NOT NULL
                  AND json_extract(meta_json, '$.tags.stage') IS NOT ?
                """,
                (stage, run_id, stage),
            ).rowcount)
        return changed


def _check_unchanged(stream: BinaryIO, before: os.stat_result) -> None:
    after = os.fstat(stream.fileno())
    if (after.st_size, after.st_mtime_ns, after.st_ctime_ns) != (
        before.st_size,
        before.st_mtime_ns,
        before.st_ctime_ns,
    ):
        raise ImportError("Transcript changed during import. Retry with a stable file.")
