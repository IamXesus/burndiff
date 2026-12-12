"""Profile recorded tool events, without building traces or fetching imported text."""

from bisect import bisect_right
from collections import defaultdict, deque
from dataclasses import dataclass, field
from itertools import batched, groupby

from burndiff.analysis.cache_diff import MESSAGE_KEYS
from burndiff.analysis.operations import _block_key, merge_blocks
from burndiff.analysis.overview import period_cutoff, timestamp, workflow_groups
from burndiff.analysis.quadratic import (
    TOOL_OUTPUTS,
    _archived,
    _cached_lifetimes,
    _database_identity,
    run_turn_pairs,
)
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


def _sessions(conn, source, model, period, hide_noise):
    cutoff = period_cutoff(period)
    for run, _, rows in workflow_groups(conn):
        pairs = run_turn_pairs(rows)
        if hide_noise and (run.run_kind == "background" or len(rows) - len(pairs) == 1):
            continue
        copies = {pairs[row["id"]]: row for row in rows if row["id"] in pairs}
        canonical = [row for row in rows if row["id"] not in pairs]
        for _, group in groupby(canonical, key=lambda row: row["session_id"]):
            turns = list(group)
            selected = []
            for row in turns:
                if (
                    source is not None
                    and source != row["source"]
                    and not (source == "codex" and row["id"] in copies)
                ):
                    continue
                if model is not None and row["model"] != model:
                    continue
                if cutoff and (
                    not (date := timestamp(row["timestamp"])) or date < cutoff
                ):
                    continue
                selected.append(row["turn_index"])
            if selected:
                yield (
                    run.id,
                    [row for row in turns if row["turn_index"] <= selected[-1]],
                    copies,
                    selected,
                )


def _records(conn, sessions):
    ids = []
    imported = set()
    for _, turns, copies, _ in sessions:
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


def _contribution(block, row, selected, boundaries):
    if block["direct_tokens"] is None or block["kind"] not in TOOL_OUTPUTS:
        return None
    index = row["turn_index"]
    if "last" in block:
        last = block["last"]
    elif row["source"] in ("demo", "proxy"):
        return None
    else:
        boundary = bisect_right(boundaries, index)
        last = boundaries[boundary] - 1 if boundary < len(boundaries) else selected[-1]
    alive = bisect_right(selected, last) - bisect_right(selected, index - 1)
    return block["direct_tokens"] * alive


def _events(repo, records, run_id, turns, copies, selected):
    """Keep Replay positions, folding a response or its copy into later request history."""
    boundaries = [
        row["turn_index"]
        for row in turns
        if row["is_compaction"]
        or (row["id"] in copies and copies[row["id"]]["is_compaction"])
    ]
    archive = _archive(repo, turns, boundaries)
    visible = set(selected)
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
            context = _contribution(block, row, selected, boundaries)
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
                if context is not None:
                    original["context"] = (original["context"] or 0) + context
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
                "visible": index in visible,
                "identity": key[1:] if key else None,
                "match": (block["tool_name"], block["args_hash"]),
                "size": block["direct_tokens"],
                "context": context,
            }
            if key:
                seen[key] = item
            elif block.get("copied"):
                copied_events[_block_key(block)].append(item)
            events.append(item)
    return events


def _aggregate(profiles, events):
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
        if call and call["visible"]:
            profiles[call["tool"]].record(call, event if event["visible"] else None)
        elif event["visible"]:
            profiles[event["tool"]].record(None, event)
    for call in events:
        if call["call"] and call["visible"] and not call.get("matched"):
            profiles[call["tool"]].record(call, None)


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


def tool_profile(conn, source, model, period, hide_noise):
    profiles = defaultdict(Profile)
    repo = Repository(conn)
    total = incomplete = 0
    for batch in batched(_sessions(conn, source, model, period, hide_noise), 64):
        records = _records(conn, batch)
        for run_id, turns, copies, selected in batch:
            total += len(selected)
            visible = set(selected)
            incomplete += sum(
                _incomplete(row, records)
                for row in turns
                if row["turn_index"] in visible
            )
            _aggregate(
                profiles, _events(repo, records, run_id, turns, copies, selected)
            )
    items = [profile.payload(tool) for tool, profile in profiles.items()]
    items.sort(
        key=lambda item: (-(item["direct_tokens"] or 0), -item["calls"], item["tool"])
    )
    return {"turns": total, "incomplete_turns": incomplete, "items": items}
