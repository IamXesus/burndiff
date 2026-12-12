"""Only a consented local watcher can register a path, never a watch payload."""

import hashlib
import json
import os
import stat
from pathlib import Path

from .classify import digest
from .scrub import scrub

_paths = {}
MAX_LINE = 8 * 1024 * 1024


def register(db: Path, path: Path):
    roots = (".codex/sessions", ".claude/projects", ".gemini/antigravity-cli/brain")
    if path.suffix != ".jsonl" or not any(
        path.is_relative_to(Path.home() / root) for root in roots
    ):
        return None
    key = digest(str(path))
    _paths[str(db.resolve()), key] = path
    return key


def strings(value):
    if isinstance(value, str) and len(value) >= 256:
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from strings(item)


def index(records, key, signature, refs):
    from burndiff.importers.base import parse_line

    for line in records.lines():
        record = parse_line(line)
        if record is None:
            continue
        if len(line) <= MAX_LINE:
            ref = (
                key,
                *signature[:2],
                records.bytes_read - len(line),
                len(line),
                hashlib.sha256(line).digest(),
            )
            for value in strings(scrub(record)):
                if len(refs) >= 512:
                    refs.pop(next(iter(refs)))
                refs[digest(value)] = ref
        yield record


def attach(conn, block_id, ref):
    conn.execute("""CREATE TABLE IF NOT EXISTS local_ranges(
        block_id INTEGER PRIMARY KEY REFERENCES blocks(id) ON DELETE CASCADE,
        source TEXT, device INTEGER, inode INTEGER, offset INTEGER, size INTEGER, checksum BLOB)""")
    conn.execute("INSERT INTO local_ranges VALUES(?,?,?,?,?,?,?)", (block_id, *ref))


def resolve(conn, block):
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name='local_ranges'"
    ).fetchone():
        return None
    row = conn.execute(
        "SELECT * FROM local_ranges WHERE block_id=?", (block["id"],)
    ).fetchone()
    if not row:
        return None
    _, key, device, inode, offset, size, checksum = row
    path = _paths.get((conn.execute("PRAGMA database_list").fetchone()[2], key))
    try:
        if (
            path
            and path.resolve() == path
            and path.is_file()
            and 0 < size <= MAX_LINE
            and offset >= 0
        ):
            with path.open("rb") as stream:
                info = os.fstat(stream.fileno())
                if stat.S_ISREG(info.st_mode) and (info.st_dev, info.st_ino) == (
                    device,
                    inode,
                ):
                    stream.seek(offset)
                    line = stream.read(size)
                    if hashlib.sha256(line).digest() == checksum:
                        for value in strings(scrub(json.loads(line))):
                            if digest(value) == block["content_hash"]:
                                return value
    except (OSError, ValueError, RecursionError, OverflowError):
        pass
    return "[detail unavailable]"
