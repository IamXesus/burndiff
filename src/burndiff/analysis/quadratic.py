"""Attribute each logical block across the turns that carry it."""

import hashlib
import json
import sqlite3
from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict, deque
from dataclasses import dataclass, field
from functools import lru_cache
from itertools import accumulate, groupby

from burndiff.ir.models import Usage
from burndiff.ir.repo import Repository
from burndiff.ir.scrub import content_text
from burndiff.ir.tokens import count_tokens

from .pricing import cost_usd
from .prompt import prompt_blocks

TOOL_OUTPUTS = {"tool_result", "file_read"}
_DEFAULT_STAGE = "default"


@dataclass(frozen=True)
class WorkflowRun:
    run_ids: tuple[int, ...]
    label: str
    source: str
    flow: str | None
    version: str | None

    @property
    def id(self) -> int:
        return self.run_ids[0]


def workflow_runs(conn: sqlite3.Connection) -> list[WorkflowRun]:
    """Recover the workflow identity of P2 captures, whose rows are stage-scoped."""
    rows = conn.execute(
        """
        SELECT r.id, r.source, r.source_key, r.label,
               COALESCE(json_extract(r.meta_json, '$.tags'), (
                   SELECT json_extract(t.meta_json, '$.tags')
                   FROM sessions AS s JOIN turns AS t ON t.session_id = s.id
                   WHERE s.run_id = r.id ORDER BY s.id, t.turn_index LIMIT 1
               )) AS tags
        FROM runs AS r WHERE r.completed_at IS NOT NULL OR r.source = 'proxy'
        ORDER BY r.id
        """
    )
    groups = defaultdict(list)
    for row in rows:
        tags = json.loads(row["tags"] or "{}")
        flow, version = tags.get("flow"), tags.get("ver")
        key = row["id"]
        if row["source"] == "proxy" and flow and version and tags.get("run"):
            scope = {k: v for k, v in tags.items() if k != "session"}
            # Redacted tags cannot always establish that two captures share a run.
            if _digest(content_text(scope)) == row["source_key"]:
                key = ("proxy", flow, version, tags["run"])
        groups[key].append((row, flow, version))
    return [
        WorkflowRun(
            tuple(row["id"] for row, _, _ in group),
            group[0][0]["label"],
            group[0][0]["source"],
            group[0][1],
            group[0][2],
        )
        for group in groups.values()
    ]


@dataclass
class BlockBurn:
    session_id: int
    stage: str
    kind: str
    role: str | None
    preview: str
    target_path: str | None = None
    tool_name: str | None = None
    args_hash: str | None = None
    is_error: bool = False
    replayed_event: bool = False
    first_seen_turn: int = 0
    last_seen_turn: int = 0
    direct_tokens: int = 0
    quadratic_tokens: int = 0
    quadratic_cost_usd: float = 0
    session_percent: float = 0
    run_percent: float = 0


@dataclass
class SessionBurn:
    id: int
    is_sidechain: bool
    turns: list[sqlite3.Row]
    blocks: list[BlockBurn]

    @property
    def quadratic_tokens(self) -> int:
        return sum(block.quadratic_tokens for block in self.blocks)


@dataclass
class FlameNode:
    name: str
    direct_tokens: int = 0
    quadratic_tokens: int = 0
    quadratic_cost_usd: float = 0
    children: dict[str, "FlameNode"] = field(default_factory=dict)

    def add(self, block: BlockBurn, path: tuple[str, ...]) -> None:
        self.direct_tokens += block.direct_tokens
        self.quadratic_tokens += block.quadratic_tokens
        self.quadratic_cost_usd += block.quadratic_cost_usd
        if path:
            name, *tail = path
            self.children.setdefault(name, FlameNode(name)).add(block, tuple(tail))


@dataclass
class RunBurn:
    run: WorkflowRun
    sessions: list[SessionBurn]
    flamegraph: FlameNode


def _digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _lifetimes(
    repo: Repository,
    turns: list[sqlite3.Row],
    source: str,
) -> list[BlockBurn]:
    positions = {turn["turn_index"]: i for i, turn in enumerate(turns)}
    indices = list(positions)
    boundaries = [turn["turn_index"] for turn in turns if turn["is_compaction"]]
    archived = source in ("proxy", "demo")
    active: dict[tuple, BlockBurn] = {}
    seen_events: dict[tuple, BlockBurn] = {}
    blocks = []
    restored = set()

    for turn in turns:
        if turn["is_compaction"] or not (archived and turn["req_blob_id"] is not None):
            active.clear()
        if not (archived and turn["req_blob_id"] is not None):
            continue
        index = turn["turn_index"]
        request = json.loads(repo.read_blob(turn["req_blob_id"]))
        restored.add(turn["id"])
        current = {}
        occurrences: Counter = Counter()
        for position, block in prompt_blocks(turn["provider"], request):
            text = content_text(block.content)
            args_hash = (
                _digest(content_text(block.args)) if block.args is not None else None
            )
            identity = (position, block.kind, block.tool_name, _digest(text), args_hash)
            key = identity, occurrences[identity]
            occurrences[identity] += 1
            existing = active.get(key)
            event = position if position[0] in ("call", "result") else None
            if existing is None:
                existing = BlockBurn(
                    turn["session_id"],
                    turn["stage"],
                    block.kind,
                    block.role,
                    text[:200],
                    block.target_path,
                    block.tool_name,
                    args_hash,
                    block.is_error,
                    replayed_event=event in seen_events,
                    first_seen_turn=index,
                    direct_tokens=count_tokens(text) if text else 0,
                )
                blocks.append(existing)
                if event is not None:
                    seen_events.setdefault(event, existing)
            existing.last_seen_turn = index
            existing.is_error |= block.is_error
            if event is not None:
                seen_events[event].is_error |= block.is_error
            current[key] = existing
        active = current

    @lru_cache(maxsize=256)
    def measured_tokens(blob_id: int) -> int:
        text = repo.read_blob(blob_id).decode()
        return count_tokens(text) if text else 0

    stored = repo.conn.execute(
        """
        SELECT b.* FROM blocks AS b JOIN turns AS t ON b.turn_id = t.id
        WHERE t.session_id = ? ORDER BY t.turn_index, b.block_index
        """,
        (turns[0]["session_id"],),
    )
    pending = defaultdict(deque)
    for row in stored:
        if row["turn_id"] in restored:
            continue
        first = row["first_seen_turn"]
        boundary = bisect_right(boundaries, first)
        stop = (
            boundaries[boundary]
            if boundary < len(boundaries)
            else turns[-1]["turn_index"] + 1
        )
        end = indices[bisect_left(indices, stop) - 1]
        if archived:
            end = min(end, row["last_seen_turn"])
        n = row["token_count"]
        if n is None:
            n = measured_tokens(row["blob_id"]) if row["blob_id"] else 0
        turn = turns[positions[first]]
        block = BlockBurn(
            turn["session_id"],
            turn["stage"],
            row["kind"],
            row["role"],
            row["preview_200c"],
            row["target_path"],
            row["tool_name"],
            row["args_hash"],
            bool(row["is_error"]),
            first_seen_turn=first,
            last_seen_turn=end,
            direct_tokens=max(0, n),
        )
        key = block.tool_name, block.args_hash
        if block.kind == "tool_call" and block.tool_name:
            pending[key].append(block)
        elif block.kind in TOOL_OUTPUTS and pending[key]:
            pending[key].popleft().is_error |= block.is_error
        blocks.append(block)
    blocks.sort(key=lambda block: block.first_seen_turn)
    return blocks


def _attribute(turns: list[sqlite3.Row], blocks: list[BlockBurn]) -> None:
    indices = [turn["turn_index"] for turn in turns]
    positions = {index: i for i, index in enumerate(indices)}
    changes = [0] * (len(turns) + 1)
    for block in blocks:
        start = positions[block.first_seen_turn]
        stop = bisect_right(indices, block.last_seen_turn)
        changes[start] += block.direct_tokens
        changes[stop] -= block.direct_tokens

    rates = []
    for turn, observed in zip(turns, accumulate(changes), strict=False):
        usage = Usage(
            turn["input_tokens"],
            0,
            turn["cached_read_tokens"],
            turn["cache_write_tokens"],
            turn["usage_source"],
        )
        cost = cost_usd(turn["model"], usage, max(0, turn["cache_write_1h"]))
        # Blend the actual cache buckets, and bound attributed spend by billed input
        # when reconstructed content estimates exceed the provider's input total.
        denominator = max(usage.input_tokens, observed)
        rates.append(max(0, cost or 0) / denominator if denominator else 0)
    cumulative_rates = list(accumulate(rates, initial=0.0))

    for block in blocks:
        start = positions[block.first_seen_turn]
        stop = bisect_right(indices, block.last_seen_turn)
        block.quadratic_tokens = block.direct_tokens * (stop - start)
        block.quadratic_cost_usd = block.direct_tokens * (
            cumulative_rates[stop] - cumulative_rates[start]
        )


def analyze_run(conn: sqlite3.Connection, run: WorkflowRun) -> RunBurn:
    placeholders = ", ".join("?" for _ in run.run_ids)
    rows = conn.execute(
        f"""
        SELECT t.id, t.session_id, t.turn_index, t.timestamp, t.provider, t.model,
               t.input_tokens, t.output_tokens, t.cached_read_tokens, t.cache_write_tokens,
               t.usage_source, t.cost_usd, t.is_compaction, t.req_blob_id, t.cache_bust_confirmed,
               t.cache_bust_reason, t.cache_bust_jsonpath, t.cache_bust_wasted_tokens,
               t.cache_bust_cost_usd, s.is_sidechain,
               COALESCE(json_extract(t.meta_json, '$.cache_write_1h_tokens'), 0) AS cache_write_1h,
               COALESCE(json_extract(t.meta_json, '$.tags.stage'), ?) AS stage
        FROM turns AS t JOIN sessions AS s ON s.id = t.session_id
        WHERE s.run_id IN ({placeholders}) ORDER BY s.id, t.turn_index
        """,
        (_DEFAULT_STAGE, *run.run_ids),
    )
    repo = Repository(conn)
    sessions = []
    flamegraph = FlameNode(run.label)
    for session_id, group in groupby(rows, key=lambda row: row["session_id"]):
        turns = list(group)
        blocks = _lifetimes(repo, turns, run.source)
        _attribute(turns, blocks)
        session = SessionBurn(session_id, bool(turns[0]["is_sidechain"]), turns, blocks)
        sessions.append(session)
        total = session.quadratic_tokens
        for block in blocks:
            block.session_percent = 100 * block.quadratic_tokens / total if total else 0
            name = block.target_path or block.tool_name or block.role or block.kind
            flamegraph.add(block, (block.stage, block.kind, name))
        for turn in turns:
            flamegraph.children.setdefault(turn["stage"], FlameNode(turn["stage"]))

    if flamegraph.quadratic_tokens:
        for session in sessions:
            for block in session.blocks:
                block.run_percent = (
                    100 * block.quadratic_tokens / flamegraph.quadratic_tokens
                )
    return RunBurn(run, sessions, flamegraph)
