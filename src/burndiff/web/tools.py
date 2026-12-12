"""Profile recorded tool events, without building traces or fetching imported text."""

import json
import zlib
from bisect import bisect_right
from collections import defaultdict, deque
from contextlib import closing
from dataclasses import dataclass, field
from itertools import batched, groupby

from burndiff.analysis.cache_diff import MESSAGE_KEYS
from burndiff.analysis.operations import _block_key, merge_blocks
from burndiff.analysis.overview import period_cutoff, timestamp, workflow_turns
from burndiff.analysis.quadratic import (
    TOOL_OUTPUTS,
    _archived,
    _cached_lifetimes,
    _database_identity,
    run_turn_pairs,
    workflow_runs,
)
from burndiff.ir.db import connect
from burndiff.ir.repo import Repository

from .trace import _event, _response_blocks

EXAMPLES = 5


@dataclass
class Profile:
    calls: int = 0
    matched: int = 0
    errors: int = 0
    outcomes: int = 0
    unmatched: int = 0
    sizes: list[int] = field(default_factory=list)
    context: int = 0
    reconstructed: int = 0
    examples: list[dict] = field(default_factory=list)

    def record(self, call, result):
        self.calls += call is not None
        self.matched += bool(call and result)
        self.unmatched += call is None
        error = bool((call and call["error"]) or (result and result["error"]))
        self.outcomes += bool(call and (result or error))
        self.errors += bool(call and error)
        size = result["size"] if result else None
        if size is not None:
            self.sizes.append(size)
            if result["context"] is not None:
                self.reconstructed += 1
                self.context += result["context"]
        event = result or call
        self.examples.append(
            {
                "run_id": event["run_id"],
                "target": event["target"],
                "number": event["number"],
                "is_error": error,
                "tokens": size,
                "status": "unmatched"
                if not call
                else "matched"
                if result
                else "missing",
            }
        )
        self.examples.sort(
            key=lambda item: (not item["is_error"], -(item["tokens"] or 0))
        )
        del self.examples[EXAMPLES:]

    def payload(self, tool):
        count = len(self.sizes)
        direct = sum(self.sizes) if count else None
        return {
            "tool": tool,
            "calls": self.calls,
            "matched_results": self.matched,
            "unmatched_results": self.unmatched,
            "errors": self.errors,
            "known_outcomes": self.outcomes,
            "sized_results": count,
            "mean_tokens": direct / count if count else None,
            "p95_tokens": sorted(self.sizes)[(95 * count - 1) // 100]
            if count
            else None,
            "direct_tokens": direct,
            "context_results": self.reconstructed,
            "context_tokens": self.context if self.reconstructed else None,
            "examples": self.examples,
        }


def _sessions(conn, run):
    rows = workflow_turns(conn, run)
    rows.sort(key=lambda row: row["member_id"])
    pairs = run_turn_pairs(rows)
    copies = {pairs[row["id"]]: row for row in rows if row["id"] in pairs}
    canonical = (row for row in rows if row["id"] not in pairs)
    for _, group in groupby(canonical, key=lambda row: row["session_id"]):
        yield list(group), copies


def _records(conn, sessions):
    ids = []
    imported = set()
    for turns, copies in sessions:
        for row in turns:
            ids.append(row["id"])
            if row["source"] not in ("demo", "proxy"):
                imported.add(row["id"])
            if copy := copies.get(row["id"]):
                ids.append(copy["id"])
    records = defaultdict(list)
    for batch in batched(ids, 900):
        rows = conn.execute(
            f"""SELECT turn_id, block_index, kind, role, content_hash, args_hash, target_path,
                       tool_name, is_error, token_count AS direct_tokens, blob_id,
                       CASE WHEN kind IN ('tool_result','file_read') THEN preview_200c ELSE '' END AS preview
                FROM blocks WHERE turn_id IN ({",".join("?" for _ in batch)})
                ORDER BY turn_id, block_index""",
            batch,
        )
        for row in rows:
            items = records[row["turn_id"]]
            if (
                row["turn_id"] not in imported
                or row["kind"] in TOOL_OUTPUTS
                or row["kind"] == "tool_call"
            ):
                items.append(dict(row))
    return records


def _archive(repo, turns, boundaries):
    archive = defaultdict(list)
    if any(map(_archived, turns)):
        for block in _cached_lifetimes(
            repo, _database_identity(repo.conn), turns, boundaries, archive_outputs=True
        ):
            archive[block.first_seen_turn].append(
                {
                    "kind": block.kind,
                    "role": block.role,
                    "tool_name": block.tool_name,
                    "target_path": block.target_path,
                    "content_hash": block.content_hash,
                    "args_hash": block.args_hash,
                    "direct_tokens": block.direct_tokens,
                    "preview": block.preview,
                    "is_error": block.is_error,
                    "last": block.last_seen_turn,
                    "event_key": block.event_key,
                }
            )
    return archive


def _turn_blocks(repo, row, stored, archive, copy):
    blocks = archive if _archived(row) else stored
    if copy:
        blocks = merge_blocks(blocks, [dict(item, copied=True) for item in copy])
    if row["source"] == "proxy" and row["provider"] == "openai_responses":
        blocks = merge_blocks(blocks, _response_blocks(repo, stored))
    return blocks


def _interval(block, row, end, boundaries):
    if block["direct_tokens"] is None or block["kind"] not in TOOL_OUTPUTS:
        return None
    index = row["turn_index"]
    if "last" in block:
        last = block["last"]
    elif row["source"] in ("demo", "proxy"):
        return None
    else:
        boundary = bisect_right(boundaries, index)
        last = boundaries[boundary] - 1 if boundary < len(boundaries) else end
    return index, last, block["direct_tokens"]


def _events(repo, records, run_id, turns, copies):
    """Keep Replay positions, folding a response or its copy into later request history."""
    boundaries = [
        row["turn_index"]
        for row in turns
        if row["is_compaction"]
        or (row["id"] in copies and copies[row["id"]]["is_compaction"])
    ]
    archive = _archive(repo, turns, boundaries)
    seen = {}
    events = []
    copied_events = {}
    for row in turns:
        turn_id, index = row["id"], row["turn_index"]
        copy = copies.get(turn_id)
        blocks = _turn_blocks(
            repo,
            row,
            records[turn_id],
            archive[index],
            records[copy["id"]] if copy else [],
        )
        previous_copies, copied_events = copied_events, defaultdict(deque)
        for position, block in enumerate(blocks):
            if block["kind"] not in TOOL_OUTPUTS and block["kind"] != "tool_call":
                continue
            key = block.get("event_key")
            event = _event(block)
            interval = _interval(block, row, turns[-1]["turn_index"], boundaries)
            original = seen.get(key)
            if (
                not original
                and "last" in block
                and (candidates := previous_copies.get(_block_key(block)))
            ):
                original = candidates.popleft()
                if key:
                    original["identity"] = key[1:]
                    seen[key] = original
            if original:
                original["error"] |= event["is_error"]
                if interval is not None:
                    original["intervals"].append(interval)
                continue
            if row["source"] not in ("demo", "proxy"):
                position = block["block_index"]
            item = {
                "run_id": run_id,
                "target": f"op:{turn_id}:{position}",
                "number": index + 1,
                "error": event["is_error"],
                "tool": event["tool"] or ("other" if block["tool_name"] else "unknown"),
                "call": block["kind"] == "tool_call",
                "identity": key[1:] if key else None,
                "match": (block["tool_name"], block["args_hash"]),
                "size": block["direct_tokens"],
                "intervals": [interval] if interval else [],
            }
            if key:
                seen[key] = item
            elif block.get("copied"):
                copied_events[_block_key(block)].append(item)
            events.append(item)
    return events


def _pairs(events):
    """Prefer provider IDs; imports retain only tool and argument fingerprints in FIFO order."""
    pending = defaultdict(deque)
    identified = {}
    for event in events:
        key = event["match"]
        identity = event["identity"]
        if event["call"]:
            if identity:
                identified[identity] = event
            pending[key].append(event)
            continue
        call = identified.pop(identity, None)
        if not call and any(key):
            queue = pending[key]
            while queue and queue[0].get("matched"):
                queue.popleft()
            if queue and not (identity and queue[0]["identity"]):
                call = queue.popleft()
                identified.pop(call["identity"], None)
        if call:
            call["matched"] = True
        yield call, event
    for call in events:
        if call["call"] and not call.get("matched"):
            yield call, None


def _incomplete(row, records):
    if (
        row["usage_source"] == "truncated"
        or row["request_truncated"]
        or row["response_truncated"]
    ):
        return True
    if _archived(row):
        return row["provider"] not in MESSAGE_KEYS
    return row["id"] not in records or row["source"] == "proxy"


def _safe_event(event):
    if event is None:
        return None
    return {
        key: event[key]
        for key in ("run_id", "target", "number", "error", "tool", "size", "intervals")
    }


def _project_pairs(repo, records, run_id, turns, copies):
    events = _events(repo, records, run_id, turns, copies)
    return [(_safe_event(call), _safe_event(result)) for call, result in _pairs(events)]


def _metadata(turns, copies, records):
    return [
        (
            row["turn_index"],
            row["source"],
            row["id"] in copies,
            row["model"],
            date.timestamp() if (date := timestamp(row["timestamp"])) else None,
            _incomplete(row, records),
        )
        for row in turns
    ]


def _project(conn, run):
    repo = Repository(conn)
    sessions = []
    latest = None
    for batch in batched(_sessions(conn, run), 64):
        records = _records(conn, batch)
        for turns, copies in batch:
            meta = _metadata(turns, copies, records)
            for _, _, _, _, date, _ in meta:
                if date is not None and (latest is None or latest < date):
                    latest = date
            pairs = _project_pairs(repo, records, run.id, turns, copies)
            copied = [row for row in turns if row["id"] in copies]
            prefix = None
            if copied and copied[-1] != turns[-1]:
                end = copied[-1]["turn_index"]
                window = [row for row in turns if row["turn_index"] <= end]
                prefix = (end, _project_pairs(repo, records, run.id, window, copies))
            sessions.append((turns[0]["session_id"], meta, pairs, prefix))
    return latest, zlib.compress(
        json.dumps(sessions, separators=(",", ":")).encode(), 1
    )


def _state(conn):
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tool_profiles'"
    ).fetchone():
        return {}
    return {
        row[0]: row[1:]
        for row in conn.execute(
            "SELECT run_id, revision, signature, latest FROM tool_profiles"
        )
    }


def _signature(run, state):
    return json.dumps(
        [(key, state[key][0] if key in state else 0) for key in run.run_ids]
    )


def refresh_tool_profiles(db, stopped=lambda: False):
    """Publish one workflow at a time, never holding the write lock during analysis."""
    with closing(connect(db, must_exist=True, initialize=False)) as conn:
        with conn:
            conn.execute("BEGIN")
            state = _state(conn)
            runs = workflow_runs(conn)
        for run in reversed(runs):
            if stopped():
                return
            signature = _signature(run, state)
            if run.id in state and state[run.id][1] == signature:
                continue
            with conn:
                conn.execute("BEGIN")
                latest, payload = _project(conn, run)
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                current = {
                    row[0]: row[1:]
                    for row in conn.execute(
                        "SELECT run_id, revision FROM tool_profiles WHERE run_id IN "
                        "(SELECT value FROM json_each(?))",
                        (json.dumps(run.run_ids),),
                    )
                }
                if signature != _signature(run, current):
                    continue
                conn.execute(
                    """
                    INSERT INTO tool_profiles(run_id, revision, signature, latest, payload)
                    SELECT id, 0, ?, ?, ? FROM runs WHERE id = ?
                    ON CONFLICT(run_id) DO UPDATE SET signature=excluded.signature,
                        latest=excluded.latest, payload=excluded.payload
                """,
                    (signature, latest, payload, run.id),
                )


def _aggregate(profiles, pairs, selected):
    visible = set(selected)
    for call, result in pairs:
        if call and call["number"] - 1 not in visible:
            call = None
        if result and result["number"] - 1 not in visible:
            result = None
        if result:
            result["context"] = (
                sum(
                    tokens
                    * (bisect_right(selected, last) - bisect_right(selected, first - 1))
                    for first, last, tokens in result["intervals"]
                )
                if result["intervals"]
                else None
            )
        if call or result:
            profiles[(call or result)["tool"]].record(call, result)


def tool_profile(conn, source, model, period, hide_noise):
    profiles = defaultdict(Profile)
    repo = Repository(conn)
    total = incomplete = 0
    cutoff = period_cutoff(period)
    since = cutoff.timestamp() if cutoff else None
    state = _state(conn)
    for run in workflow_runs(conn):
        if source is not None and source not in run.sources:
            continue
        if hide_noise and run.run_kind == "background":
            continue
        cached = state.get(run.id)
        raw = None
        if cached and cached[1] == _signature(run, state):
            if since is not None and (cached[2] is None or cached[2] < since):
                continue
            payload = conn.execute(
                "SELECT payload FROM tool_profiles WHERE run_id=?", (run.id,)
            ).fetchone()[0]
            sessions = json.loads(zlib.decompress(payload))
        else:
            raw = {
                rows[0]["session_id"]: (rows, copies)
                for rows, copies in _sessions(conn, run)
            }
            sessions = [
                (key, _metadata(rows, copies, {}), None, None)
                for key, (rows, copies) in raw.items()
            ]
        if hide_noise and len(sessions) == 1 and len(sessions[0][1]) == 1:
            continue
        for session_id, meta, pairs, prefix in sessions:
            selected = []
            missing = 0
            for index, origin, copied, name, date, partial in meta:
                if (
                    source is not None
                    and source != origin
                    and not (source == "codex" and copied)
                ):
                    continue
                if model is not None and model != name:
                    continue
                if since is not None and (date is None or date < since):
                    continue
                selected.append(index)
                missing += partial
            if not selected:
                continue
            total += len(selected)
            if prefix and selected[-1] == prefix[0]:
                pairs = prefix[1]
            elif pairs is None or selected[-1] != meta[-1][0]:
                if raw is None:
                    raw = {
                        rows[0]["session_id"]: (rows, copies)
                        for rows, copies in _sessions(conn, run)
                    }
                rows, copies = raw[session_id]
                turns = [row for row in rows if row["turn_index"] <= selected[-1]]
                records = _records(conn, [(turns, copies)])
                visible = set(selected)
                missing = sum(
                    _incomplete(row, records)
                    for row in turns
                    if row["turn_index"] in visible
                )
                pairs = _project_pairs(repo, records, run.id, turns, copies)
            incomplete += missing
            _aggregate(profiles, pairs, selected)
    items = [profile.payload(tool) for tool, profile in profiles.items()]
    items.sort(
        key=lambda item: (-(item["direct_tokens"] or 0), -item["calls"], item["tool"])
    )
    return {"turns": total, "incomplete_turns": incomplete, "items": items}
