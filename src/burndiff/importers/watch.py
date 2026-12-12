"""Follow growing JSONL transcripts and deliver replayable session batches."""

import json
import os
import sqlite3
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import sleep
from typing import BinaryIO

import httpx

from burndiff.ir.classify import digest
from burndiff.ir.models import Session, Turn
from burndiff.ir.scrub import content_text
from burndiff.ir.watch_batch import (
    MAX_INGEST_BYTES,
    WatchAck,
    WatchBatch,
    WatchSession,
    WatchTurn,
)

from .antigravity import conversation_id
from .base import (
    Format,
    JsonlRecords,
    _signature,
    read_turns,
    transcript_run_meta,
    transcript_tags,
)
from .codex import watch_snapshot_end

_ANTIGRAVITY_FILES = {"transcript.jsonl", "transcript_full.jsonl"}
_BATCH_TURNS = 16


class WatchError(ValueError):
    pass


def target_url(target: str) -> httpx.URL:
    try:
        url = httpx.URL(target)
    except httpx.InvalidURL:
        raise WatchError("Invalid ingest target URL.") from None
    if (
        url.scheme not in {"http", "https"}
        or not url.host
        or url.userinfo
        or url.query
        or url.fragment
    ):
        raise WatchError(
            "Use an HTTP(S) ingest URL without credentials, query or fragment."
        )
    path = url.path.rstrip("/")
    return url.copy_with(
        path=path if path.endswith("/api/ingest") else path + "/api/ingest"
    )


def _remote_ack(client: httpx.Client, target: httpx.URL, body: bytes) -> WatchAck:
    for attempt in range(3):
        try:
            response = client.post(target, content=body)
        except httpx.TransportError:
            pass
        else:
            if response.status_code == 200:
                try:
                    data = response.json()
                    if isinstance(data, dict) and all(
                        type(data.get(key)) is int and data[key] >= 0
                        for key in (
                            "run_id",
                            "accepted_turns",
                            "max_turn_index",
                            "last_turn_blocks",
                        )
                    ):
                        return data
                except (ValueError, RecursionError):
                    pass
            elif response.status_code not in {408, 429} and response.status_code < 500:
                raise WatchError(
                    f"Ingest rejected the batch (HTTP {response.status_code})."
                )
        if attempt < 2:
            sleep(0.5 * 2**attempt)
    raise WatchError("Ingest did not acknowledge the batch after three attempts.")


def send_remote(client: httpx.Client, target: httpx.URL, batch: WatchBatch) -> WatchAck:
    body = batch.model_dump_json().encode()
    if len(body) <= MAX_INGEST_BYTES:
        return _remote_ack(client, target, body)
    if len(batch.turns) == 1:
        raise WatchError(
            "A single turn exceeds the 8 MiB ingest limit. Use a local database."
        )
    mid = len(batch.turns) // 2
    first = send_remote(
        client, target, batch.model_copy(update={"turns": batch.turns[:mid]})
    )
    last = send_remote(
        client, target, batch.model_copy(update={"turns": batch.turns[mid:]})
    )
    return {**last, "accepted_turns": first["accepted_turns"] + last["accepted_turns"]}


def _discover(paths: list[Path], source: Format) -> Iterator[tuple[Path, Format]]:
    found = {}
    if paths:
        for path in paths:
            path = path.expanduser()
            if path.is_file():
                found[path.resolve()] = source
            elif path.is_dir():
                found.update((file.resolve(), source) for file in path.rglob("*.jsonl"))
            else:
                raise WatchError("A watch path does not exist.")
    else:
        roots = {
            Format.ANTIGRAVITY: (
                ".gemini/antigravity-cli/brain",
                "*/.system_generated/logs/transcript*.jsonl",
            ),
            Format.CODEX: (".codex/sessions", "**/*.jsonl"),
            Format.CLAUDE: (".claude/projects", "**/*.jsonl"),
        }
        for kind, (root, pattern) in roots.items():
            if source in (Format.AUTO, kind):
                found.update(
                    (path.resolve(), kind)
                    for path in (Path.home() / root).glob(pattern)
                    if kind is not Format.ANTIGRAVITY or path.name in _ANTIGRAVITY_FILES
                )
    for path in list(found):
        if path.name in _ANTIGRAVITY_FILES and found[path] in (
            Format.AUTO,
            Format.ANTIGRAVITY,
        ):
            for name in sorted(_ANTIGRAVITY_FILES):
                sibling = path.with_name(name)
                if sibling.is_file():
                    found.setdefault(sibling, found[path])
    # Prefer full blocks on a bootstrap and still follow a compact log that is ahead.
    yield from sorted(
        found.items(),
        key=lambda item: (
            item[0].parent,
            item[0].name != "transcript_full.jsonl",
            item[0],
        ),
    )


def _source_key(path: Path, source: Format) -> str:
    locator = str(path)
    if source is Format.ANTIGRAVITY:
        if path.name in _ANTIGRAVITY_FILES:
            locator = str(path.with_name("transcript.jsonl"))
        locator = conversation_id(path) or locator
    return digest(f"{source.value}:{locator}")


class _Reader:
    """Hold the normal import parser at the last complete line between polls."""

    def __init__(self, path: Path, source: Format):
        self.source = source
        self.totals = set()
        self.pending = ()
        self.turns = read_turns(self._records(), source, path, self.totals)
        self.offset = 0
        self.signature = []
        self.anchor = b""
        self.tags = {}
        self.priority = 0
        self.refs = {}
        self.local_key = None

    def _records(self) -> Iterator[dict | None]:
        while True:
            yield from self.pending
            # The parser exposes its current tail, then yields a matching boundary.
            yield None

    def _anchor(self, stream: BinaryIO) -> bytes:
        start = max(0, self.offset - 2048)
        stream.seek(0)
        head = stream.read(min(2048, self.offset))
        stream.seek(start)
        return head + stream.read(self.offset - start)

    def can_resume(self, stream: BinaryIO, signature: list[int]) -> bool:
        return (
            signature[:2] == self.signature[:2]
            and signature[2] > self.signature[2]
            and self._anchor(stream) == self.anchor
        )

    def read(
        self, stream: BinaryIO, signature: list[int], follow: bool
    ) -> Iterator[Turn]:
        stream.seek(self.offset)
        end = signature[2]
        if self.source is Format.CODEX:
            end = watch_snapshot_end(
                JsonlRecords(stream, stop_at=end), self.totals, follow=follow
            )
            stream.seek(self.offset)
        records = JsonlRecords(stream, stop_at=end)
        if self.local_key:
            from burndiff.ir.local_refs import index
            self.pending = index(records,self.local_key,signature,self.refs)
        else:
            self.pending = records
        for turn in self.turns:
            if turn is None:
                break
            yield turn
        self.pending = ()
        self.offset = records.bytes_read
        self.signature = signature
        self.anchor = self._anchor(stream)


class Watcher:
    def __init__(
        self, state: Path, destination: str, send: Callable[[WatchBatch], WatchAck],
        *, follow: bool = False, since: datetime | None = None,
        until: datetime | None = None,
        local_db: Path | None = None,
        local_send=None,
        kandev: bool = False,
    ):
        self.state = state.expanduser().resolve()
        self.destination = digest(destination)
        self.send = send
        self.local_db = local_db
        self.local_send = local_send
        self.kandev = kandev
        self.pairs = set()
        self.follow = follow
        self.since = since
        self.until = until
        self.undated = 0
        self.readers = {}
        try:
            self.data = json.loads(self.state.read_text(encoding="utf-8"))
        except FileNotFoundError:
            self.data = {"version": 1, "destinations": {}}
        except (ValueError, UnicodeError):
            raise WatchError("Invalid watch state JSON.") from None
        if not (
            isinstance(self.data, dict)
            and self.data.get("version") == 1
            and isinstance(self.data.get("destinations"), dict)
        ):
            raise WatchError("Unsupported watch state format.")
        self.cursor = self.data["destinations"].setdefault(
            self.destination, {"files": {}, "sessions": {}}
        )

    def _save(self) -> None:
        self.state.parent.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="w", dir=self.state.parent, encoding="utf-8", delete=False
        ) as out:
            temp = Path(out.name)
            try:
                json.dump(self.data, out, separators=(",", ":"))
                out.flush()
                os.fsync(out.fileno())
                out.close()
                temp.replace(self.state)
            finally:
                temp.unlink(missing_ok=True)

    def _deliver(
        self,
        source_key: str,
        label: str,
        reader: _Reader,
        session: Session,
        turns: list[WatchTurn],
        progress: dict,
    ) -> None:
        run_meta = transcript_run_meta(reader.tags)
        run_meta["label_priority"] = reader.priority
        batch = WatchBatch(
            source=reader.source.value,
            source_key=source_key,
            label=reader.tags.get("task_title") or label,
            run_meta=run_meta,
            session=WatchSession(
                source_session_id=session.source_session_id,
                is_sidechain=session.is_sidechain,
                started_at=session.started_at,
            ),
            turns=turns,
        )
        ack = self.local_send(batch,reader.refs) if self.local_send else self.send(batch)
        tail = turns[-1]
        if ack["max_turn_index"] < tail.turn_index or (
            ack["max_turn_index"] == tail.turn_index
            and ack["last_turn_blocks"] < len(tail.blocks)
        ):
            raise WatchError("Ingest acknowledged an earlier transcript position.")
        progress[
            digest(content_text((session.source_session_id, session.is_sidechain)))
        ] = [
            tail.turn_index,
            len(tail.blocks),
        ]

    def _scan_file(self, path: Path, source: Format, stopped: Callable[[], bool] | None) -> bool:
        file_key = digest(str(path))
        from burndiff.ir.local_refs import register
        local_key = register(self.local_db,path) if self.local_db else None
        with path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            signature = [
                stat.st_dev,
                stat.st_ino,
                stat.st_size,
                stat.st_mtime_ns,
                stat.st_ctime_ns,
            ]
            file_position = [source.value, self.follow, *signature]
            if self.kandev:
                file_position.append("kandev")
            if self.cursor["files"].get(file_key) == file_position:
                if self.kandev and (pair := self.cursor.get("kandev", {}).get(file_key)):
                    self.pairs.add(tuple(pair))
                return False
            reader = self.readers.pop(path, None)
            if (
                reader is None
                or source not in (Format.AUTO, reader.source)
                or not reader.can_resume(stream, signature)
            ):
                if source is Format.AUTO:
                    source = next(
                        (
                            kind
                            for record in JsonlRecords(stream, stop_at=stat.st_size)
                            if (kind := _signature(record)) is not None
                        ),
                        Format.AUTO,
                    )
                    if source is Format.AUTO:
                        return False
                reader = _Reader(path, source)

            reader.local_key = local_key
            source_key = _source_key(path, reader.source)
            conversation = (
                conversation_id(path) if reader.source is Format.ANTIGRAVITY else None
            )
            progress = dict(self.cursor["sessions"].get(source_key, {}))
            pending = []
            session = None
            changed = False
            for turn in reader.read(stream, signature, self.follow):
                if stopped and stopped():
                    return changed
                if self.since is not None:
                    try:
                        stamp = datetime.fromisoformat(turn.timestamp or "")
                        if stamp.tzinfo is None:
                            raise ValueError
                    except ValueError:
                        self.undated += 1
                        continue
                    if stamp < self.since or (self.until and stamp > self.until):
                        continue
                reader.priority = transcript_tags(turn, reader.tags, reader.priority)
                if conversation and turn.session.source_session_id != conversation:
                    turn.session = replace(turn.session, source_session_id=conversation)
                key = digest(
                    content_text(
                        (turn.session.source_session_id, turn.session.is_sidechain)
                    )
                )
                if [turn.turn_index, len(turn.blocks)] <= progress.get(key, [-1, 0]):
                    continue
                if pending and (
                    turn.session != session or len(pending) >= _BATCH_TURNS
                ):
                    self._deliver(
                        source_key, path.name, reader, session, pending, progress
                    )
                    pending = []
                    changed = True
                session = turn.session
                pending.append(WatchTurn.from_turn(turn))
            if pending:
                self._deliver(source_key, path.name, reader, session, pending, progress)
                changed = True

        # A failed delivery leaves the saved frontier and parser checkpoint untouched.
        if changed or progress or self.since is not None:
            old_cursor = self.cursor
            self.cursor = {
                "sessions": {**old_cursor["sessions"], source_key: progress},
                "files": {**old_cursor["files"], file_key: file_position},
            }
            if self.kandev:
                pair = (reader.tags.get("kandev_task_id"), reader.tags.get("kandev_session_id"))
                self.cursor["kandev"] = {**old_cursor.get("kandev", {}), file_key: pair}
                if all(pair):
                    self.pairs.add(pair)
            self.data["destinations"][self.destination] = self.cursor
            try:
                self._save()
            except OSError:
                self.data["destinations"][self.destination] = self.cursor = old_cursor
                raise
        self.readers[path] = reader
        if len(self.readers) > 16:
            del self.readers[next(iter(self.readers))]
        return changed

    def scan(
        self, paths: list[Path], source: Format, *, stopped: Callable[[], bool] | None = None
    ) -> int:
        changed = 0
        error = None
        for path, kind in _discover(paths, source):
            if stopped and stopped():
                break
            try:
                if path == self.state:
                    raise WatchError(
                        "Watch state and transcript paths must be different."
                    )
                changed += self._scan_file(path, kind, stopped)
            except (OSError, sqlite3.Error, WatchError) as exc:
                self.readers.pop(path, None)
                error = exc
        if error is not None:
            raise error
        return changed


def watch_loop(
    watcher: Watcher,
    paths: list[Path],
    source: Format,
    interval: float,
    once: bool,
    on_error: Callable[[Exception], None],
    metadata: Callable[[Watcher], None] | None = None,
) -> int:
    while True:
        try:
            watcher.pairs.clear()
            updated = watcher.scan(paths, source)
            if metadata:
                metadata(watcher)
        except (OSError, sqlite3.Error, WatchError) as exc:
            if once:
                raise
            on_error(exc)
        else:
            if once:
                return updated
        sleep(interval)
