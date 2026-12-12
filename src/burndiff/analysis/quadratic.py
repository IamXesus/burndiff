"""Attribute each logical block across the turns that carry it."""

import hashlib
import json
import sqlite3
from bisect import bisect_left, bisect_right
from collections import Counter, OrderedDict, defaultdict, deque
from concurrent.futures import Future
from dataclasses import dataclass, field, replace
from functools import lru_cache
from itertools import accumulate, groupby
from pathlib import Path
from threading import Lock

from burndiff.ir.classify import explicit_run_key, identity
from burndiff.ir.models import Block
from burndiff.ir.repo import Repository, is_expanded_call
from burndiff.ir.scrub import REDACTED, content_text
from burndiff.ir.tokens import count_tokens

from .pricing import (
    PricingCatalog,
    load_pricing,
    price_for,
    resolve_bust_cost,
    resolve_turn_cost,
)
from .prompt import PromptPrefix, PromptState, prompt_blocks

TOOL_OUTPUTS = {"tool_result", "file_read"}
DEFAULT_STAGE = "default"
TURN_IDENTITY_SQL = """
    r.source, t.source_turn_id,
    json_extract(r.meta_json, '$.live') AS live_source,
    json_extract(t.meta_json, '$.provider_response_id') AS provider_response_id,
    COALESCE(json_extract(t.meta_json, '$.turn_id'),
             json_extract(t.meta_json, '$.context_id')) AS legacy_context_id
"""
TURN_CONTEXT_SQL = """
    COALESCE(json_extract(t.meta_json, '$.tags.stage'),
             json_extract(r.meta_json, '$.tags.stage'), ?) AS stage,
    COALESCE(json_extract(t.meta_json, '$.cache_write_1h_tokens'), 0) AS cache_write_1h,
    json_extract(t.meta_json, '$.latency_ms') AS latency_ms
"""
WORKFLOW_RUNS_SQL = """
    SELECT r.id, r.source, r.source_key, r.label, r.created_at, r.meta_json,
           json_extract(r.meta_json, '$.kandev_task_id') AS kandev_task_id,
           json_extract(r.meta_json, '$.run_kind') AS run_kind,
           COALESCE(json_extract(r.meta_json, '$.label_priority'), 0) AS label_priority,
           COALESCE(json_extract(r.meta_json, '$.tags'), (
               SELECT json_extract(t.meta_json, '$.tags')
               FROM turns AS t WHERE t.session_id = (
                   SELECT s.id FROM sessions AS s
                   WHERE s.run_id = r.id AND EXISTS (
                       SELECT 1 FROM turns AS recorded WHERE recorded.session_id = s.id
                   )
                   ORDER BY s.id LIMIT 1
               )
               ORDER BY t.turn_index LIMIT 1
           )) AS tags
    FROM runs AS r WHERE r.completed_at IS NOT NULL OR r.source = 'proxy'
"""


@dataclass(frozen=True)
class WorkflowRun:
    run_ids: tuple[int, ...]
    label: str
    source: str
    flow: str | None
    version: str | None
    sources: tuple[str, ...] = ()
    run_kind: str | None = None
    kandev_task_id: str | None = None

    @property
    def id(self) -> int:
        return self.run_ids[0]


def workflow_runs(conn: sqlite3.Connection) -> list[WorkflowRun]:
    """Group stage-scoped rows by their workflow run identity."""
    return group_workflow_runs(conn.execute(f"{WORKFLOW_RUNS_SQL} ORDER BY r.id"))


def group_workflow_runs(rows) -> list[WorkflowRun]:
    groups = defaultdict(list)
    for row in rows:
        tags = json.loads(row["tags"] or "{}")
        flow, version, run = (tags.get(name) for name in ("flow", "ver", "run"))
        key = row["id"]
        if task_id := identity(row["kandev_task_id"]):
            key = ("kandev", task_id)
        elif row["source"] == "proxy":
            # Redacted tags cannot always establish that two captures share a run.
            if flow and version and run and explicit_run_key(tags) == row["source_key"]:
                key = ("proxy", flow, version, run)
        elif all(
            isinstance(tag, str) and tag.strip() and REDACTED not in tag
            for tag in (flow, version, run)
        ):
            key = ("import", flow, version, run)
        groups[key].append((row, flow, version))
    return [
        WorkflowRun(
            tuple(row["id"] for row, _, _ in group),
            max(group, key=lambda member: member[0]["label_priority"])[0]["label"],
            group[0][0]["source"],
            group[0][1],
            group[0][2],
            tuple(sorted({row["source"] for row, _, _ in group})),
            "kandev"
            if isinstance(key, tuple) and key[0] == "kandev"
            else group[0][0]["run_kind"],
            key[1] if isinstance(key, tuple) and key[0] == "kandev" else None,
        )
        for key, group in groups.items()
    ]


def run_turn_pairs(turns) -> dict[int, int]:
    """Map confirmed Codex copies to their canonical archived turn IDs."""
    turns = sorted(turns, key=lambda row: (row["session_id"], row["turn_index"]))
    captured = defaultdict(deque)
    for row in turns:
        if (
            row["source"] == "proxy"
            and row["provider"] == "openai_responses"
            and row["req_blob_id"] is not None
            and (response_id := identity(row["source_turn_id"]))
        ):
            captured[response_id].append(row["id"])
    pairs = {}
    for row in turns:
        if row["source"] == "codex":
            response_id = identity(row["provider_response_id"])
            if (
                not response_id
                and not row["live_source"]
                and row["source_turn_id"] != row["legacy_context_id"]
            ):
                # Older imports used the provider ID when it was present.
                response_id = identity(row["source_turn_id"])
            if response_id and captured[response_id]:
                pairs[row["id"]] = captured[response_id].popleft()
    return pairs


def dedupe_run_turns(rows) -> list[sqlite3.Row]:
    turns = list(rows)
    pairs = run_turn_pairs(turns)
    return [row for row in turns if row["id"] not in pairs]


@dataclass(slots=True)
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
    cost_known: bool = True
    turns_alive: int = 0
    from_exec: bool = False
    content_hash: str | None = None
    read_unverified: bool = False
    event_key: tuple | None = None

    @property
    def category(self) -> str:
        return "system" if self.kind == "msg" and self.role == "system" else self.kind

    @property
    def name(self) -> str:
        return self.target_path or self.tool_name or self.role or self.kind


@dataclass
class SessionBurn:
    id: int
    is_sidechain: bool
    turns: list[dict]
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
    cost_known: bool = True

    def add(self, block: BlockBurn, path: tuple[str, ...]) -> None:
        self.direct_tokens += block.direct_tokens
        self.quadratic_tokens += block.quadratic_tokens
        self.quadratic_cost_usd += block.quadratic_cost_usd
        self.cost_known &= block.cost_known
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


def _archived(turn: dict) -> bool:
    return turn["source"] in ("proxy", "demo") and turn["req_blob_id"] is not None


def _archived_lifetimes(
    repo: Repository,
    turns: list[dict],
    boundaries: list[int],
    *,
    use_prefix: bool,
    measure: bool = True,
    full_text: bool = False,
    outputs_only: bool = False,
) -> list[BlockBurn]:
    active: dict[tuple, BlockBurn] = {}
    seen_events: dict[tuple, BlockBurn] = {}
    blocks = []
    previous = -1
    provider = None
    prefix = None
    state = PromptState()
    occurrences: Counter = Counter()
    # Keep only queued origins. A result in a new tail can mark one of them
    # (and the first occurrence of its event) as failed.
    pending: dict[int, tuple[Block, BlockBurn, BlockBurn]] = {}

    for turn in turns:
        archived = _archived(turn)
        index = turn["turn_index"]
        reset = not archived or bisect_right(boundaries, index) > bisect_right(
            boundaries, previous
        )
        data = repo.read_blob(turn["req_blob_id"]) if archived else b""
        request = (
            prefix.extend(provider, data)
            if not reset and prefix is not None and provider == turn["provider"]
            else None
        )
        append = request is not None
        if not append:
            for block in active.values():
                block.last_seen_turn = previous
            if reset:
                active.clear()
            provider = turn["provider"]
            prefix = None
            state = PromptState()
            occurrences.clear()
            pending.clear()
            if archived:
                request = json.loads(data)
                if use_prefix:
                    prefix = PromptPrefix.from_request(provider, request, data)
        previous = index
        if not archived:
            continue

        positioned = prompt_blocks(provider, request, state=state)
        queued = {
            id(block)
            for entries in state.calls.values()
            for call in entries
            for block, _ in call
        }
        for key in pending.keys() - queued:
            origin, block, first_event = pending.pop(key)
            block.is_error |= origin.is_error
            first_event.is_error |= origin.is_error

        current = active if append else {}
        for position, block in positioned:
            text = content_text(block.content)
            args_hash = (
                _digest(content_text(block.args)) if block.args is not None else None
            )
            identity = (position, block.kind, block.tool_name, _digest(text), args_hash)
            key = identity, occurrences[identity]
            occurrences[identity] += 1
            existing = active.get(key)
            event = (
                position  # Includes the operation or image index for an exec.
                if position[0] in ("call", "result")
                else None
            )
            if existing is None:
                existing = BlockBurn(
                    turn["session_id"],
                    turn["stage"],
                    block.kind,
                    block.role,
                    text if full_text else text[:200],
                    block.target_path,
                    block.tool_name,
                    args_hash,
                    block.is_error,
                    replayed_event=event in seen_events,
                    event_key=event,
                    first_seen_turn=index,
                    direct_tokens=(
                        block.token_count
                        if block.token_count is not None
                        else count_tokens(text)
                        if text
                        and measure
                        and (not outputs_only or block.kind in TOOL_OUTPUTS)
                        else 0
                    ),
                    from_exec=block.kind == "tool_call"
                    and block.token_count is not None,
                    content_hash=identity[3],
                    read_unverified=block.kind == "file_read"
                    and (REDACTED in text or block.token_count is not None),
                )
                blocks.append(existing)
                if event is not None:
                    seen_events.setdefault(event, existing)
            existing.last_seen_turn = index
            existing.is_error |= block.is_error
            if event is not None:
                seen_events[event].is_error |= block.is_error
            if prefix is not None and id(block) in queued:
                pending[id(block)] = (block, existing, seen_events.get(event, existing))
            current[key] = existing
        active = current

    for block in active.values():
        block.last_seen_turn = previous
    return blocks


def _lifetimes(
    repo: Repository,
    turns: list[dict],
    boundaries: list[int],
    *,
    use_prefix: bool = True,
) -> list[BlockBurn]:
    positions = {turn["turn_index"]: i for i, turn in enumerate(turns)}
    indices = list(positions)
    by_id = {turn["id"]: turn for turn in turns}
    blocks = _archived_lifetimes(repo, turns, boundaries, use_prefix=use_prefix)
    stored_ids = tuple(turn["id"] for turn in turns if not _archived(turn))
    if not stored_ids:
        return blocks

    @lru_cache(maxsize=256)
    def measured_tokens(blob_id: int) -> int:
        text = repo.read_blob(blob_id).decode()
        return count_tokens(text) if text else 0

    placeholders = ", ".join("?" for _ in stored_ids)
    stored = repo.conn.execute(
        f"""
        SELECT b.* FROM blocks AS b JOIN turns AS t ON b.turn_id = t.id
        WHERE b.turn_id IN ({placeholders}) ORDER BY t.turn_index, b.block_index
        """,
        stored_ids,
    )
    pending = defaultdict(deque)
    verified_reads = {}
    for row in stored:
        first = row["first_seen_turn"]
        if first not in positions:
            continue
        boundary = bisect_right(boundaries, first)
        stop = (
            boundaries[boundary]
            if boundary < len(boundaries)
            else turns[-1]["turn_index"] + 1
        )
        end = indices[bisect_left(indices, stop) - 1]
        if by_id[row["turn_id"]]["source"] in ("proxy", "demo"):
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
            # Only expanded exec calls supply an allocated call-token count.
            from_exec=is_expanded_call(row),
            content_hash=row["content_hash"],
            read_unverified=row["kind"] == "file_read" and not row["blob_id"],
        )
        if block.kind == "file_read" and row["blob_id"]:
            blob = row["blob_id"]
            if blob not in verified_reads:
                verified_reads[blob] = None
            else:
                if verified_reads[blob] is None:
                    verified_reads[blob] = REDACTED.encode() not in repo.read_blob(blob)
                block.read_unverified = not verified_reads[blob]
        key = block.tool_name, block.args_hash
        if block.kind == "tool_call" and block.tool_name:
            pending[key].append(block)
        elif block.kind in TOOL_OUTPUTS and pending[key]:
            origin = pending[key].popleft()
            origin.is_error |= block.is_error
            if block.kind == "file_read" and origin.from_exec:
                block.read_unverified = True
        blocks.append(block)
    blocks.sort(key=lambda block: block.first_seen_turn)
    return blocks


def attribution_denominators(turns: list[dict], blocks: list[BlockBurn]) -> list[int]:
    indices = [turn["turn_index"] for turn in turns]
    positions = {index: i for i, index in enumerate(indices)}
    changes = [0] * (len(turns) + 1)
    for block in blocks:
        start = positions[block.first_seen_turn]
        stop = bisect_right(indices, block.last_seen_turn)
        changes[start] += block.direct_tokens
        changes[stop] -= block.direct_tokens

    return [
        max(turn["input_tokens"], observed)
        for turn, observed in zip(turns, accumulate(changes), strict=False)
    ]


def attribution_rate(turn: dict, cost: float | None, denominator: int, catalog) -> float:
    input_tokens, output_tokens = turn["input_tokens"], turn["output_tokens"]
    if cost is None or not input_tokens or not denominator:
        return 0.0
    price = price_for(turn["model"], input_tokens, catalog)
    input_cost = (
        max(0.0, cost - output_tokens * price.output / 1_000_000)
        if price is not None
        else cost * input_tokens / (input_tokens + output_tokens)
    )
    return input_cost / denominator


def _attribute(
    turns: list[dict], blocks: list[BlockBurn], catalog: PricingCatalog
) -> None:
    indices = [turn["turn_index"] for turn in turns]
    positions = {index: i for i, index in enumerate(indices)}
    rates = [
        attribution_rate(turn, turn["cost_usd"], denominator, catalog)
        for turn, denominator in zip(turns, attribution_denominators(turns, blocks), strict=True)
    ]
    cumulative_rates = list(accumulate(rates, initial=0.0))
    cumulative_unknown = list(
        accumulate((turn["cost_usd"] is None for turn in turns), initial=0)
    )

    for block in blocks:
        start = positions[block.first_seen_turn]
        stop = bisect_right(indices, block.last_seen_turn)
        block.turns_alive = stop - start
        block.quadratic_tokens = block.direct_tokens * block.turns_alive
        block.cost_known = cumulative_unknown[stop] == cumulative_unknown[start]
        block.quadratic_cost_usd = block.direct_tokens * (
            cumulative_rates[stop] - cumulative_rates[start]
        )


_LIFETIME_CACHE_SIZE = 64
_lifetime_cache: OrderedDict[tuple, tuple[BlockBurn, ...]] = OrderedDict()
_lifetime_flights: dict[tuple, Future[tuple[BlockBurn, ...]]] = {}
_lifetime_lock = Lock()


def _database_identity(conn: sqlite3.Connection) -> tuple:
    filename = next(
        row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"
    )
    if filename:
        try:
            stat = Path(filename).stat()
        except OSError:
            pass
        else:
            return filename, stat.st_dev, stat.st_ino
    return (id(conn),)


def _stored_block_watermark(conn: sqlite3.Connection, turns: list[dict]) -> tuple:
    stored_ids = tuple(turn["id"] for turn in turns if not _archived(turn))
    if not stored_ids:
        return (0, 0)
    placeholders = ", ".join("?" for _ in stored_ids)
    return tuple(
        conn.execute(
            f"SELECT COUNT(*), COALESCE(MAX(id), 0) FROM blocks WHERE turn_id IN ({placeholders})",
            stored_ids,
        ).fetchone()
    )


def _cached_lifetimes(
    repo: Repository,
    db_identity: tuple,
    turns: list[dict],
    boundaries: list[int],
    *,
    archive_outputs: bool = False,
) -> list[BlockBurn]:
    def compute():
        if archive_outputs:
            return _archived_lifetimes(
                repo, turns, boundaries, use_prefix=True, outputs_only=True
            )
        return _lifetimes(repo, turns, boundaries)

    # A connection's ID can be reused after it closes. Keep transient databases
    # out of the process-wide cache.
    if len(db_identity) == 1:
        return compute()
    all_archived = all(map(_archived, turns))
    if archive_outputs or all_archived:
        ids = [turn["req_blob_id"] for turn in turns if _archived(turn)]
        watermark = tuple(
            tuple(row)
            for row in repo.conn.execute(
                "SELECT id, sha256 FROM blobs WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id",
                (json.dumps(ids),),
            )
        )
    else:
        watermark = _stored_block_watermark(repo.conn, turns)
    fingerprint = tuple(
        (
            turn["id"],
            turn["turn_index"],
            turn["req_blob_id"],
            turn["is_compaction"],
            turn["source"],
            turn["stage"],
            turn["provider"],
        )
        for turn in turns
    )
    key = (
        db_identity,
        turns[0]["session_id"],
        fingerprint,
        archive_outputs,
        watermark,
        tuple(boundaries),
    )
    with _lifetime_lock:
        if archive_outputs and all_archived:
            full = (*key[:3], False, watermark, tuple(boundaries))
            if full in _lifetime_cache or full in _lifetime_flights:
                key = full
        raw = _lifetime_cache.get(key)
        if raw is not None:
            _lifetime_cache.move_to_end(key)
        flight = _lifetime_flights.get(key) if raw is None else None
        owner = raw is None and flight is None
        if owner:
            flight = _lifetime_flights[key] = Future()

    if owner:
        try:
            raw = tuple(compute())
        except BaseException as error:
            flight.set_exception(error)
            raise
        else:
            with _lifetime_lock:
                _lifetime_cache[key] = raw
                if len(_lifetime_cache) > _LIFETIME_CACHE_SIZE:
                    _lifetime_cache.popitem(last=False)
            flight.set_result(raw)
        finally:
            with _lifetime_lock:
                del _lifetime_flights[key]
    elif flight is not None:
        raw = flight.result()

    # Published snapshots stay private and are never mutated. Both live
    # attribution and callers receive their own copies.
    return [replace(block) for block in raw]


def analyze_run(
    conn: sqlite3.Connection,
    run: WorkflowRun,
    catalog: PricingCatalog | None = None,
    *,
    turn_ids: set[int] | None = None,
    use_cache: bool = True,
) -> RunBurn:
    if conn.in_transaction:
        return _analyze_run(conn, run, catalog, turn_ids, use_cache)
    # CLI callers also need one snapshot for the turn list, watermark and blocks.
    with conn:
        conn.execute("BEGIN")
        return _analyze_run(conn, run, catalog, turn_ids, use_cache)


def _analyze_run(
    conn: sqlite3.Connection,
    run: WorkflowRun,
    catalog: PricingCatalog | None,
    turn_ids: set[int] | None,
    use_cache: bool,
) -> RunBurn:
    if catalog is None:
        catalog = load_pricing()
    db_identity = _database_identity(conn) if use_cache else ()
    placeholders = ", ".join("?" for _ in run.run_ids)
    rows = conn.execute(
        f"""
        SELECT t.id, t.session_id, t.turn_index, t.timestamp, t.provider, t.model,
               t.input_tokens, t.output_tokens, t.cached_read_tokens, t.cache_write_tokens,
               t.usage_source, t.cost_usd, t.is_compaction, t.req_blob_id, t.cache_bust_confirmed,
               t.cache_bust_reason, t.cache_bust_jsonpath, t.cache_bust_wasted_tokens,
               t.cache_bust_cost_usd, s.is_sidechain, {TURN_CONTEXT_SQL}, {TURN_IDENTITY_SQL},
               CAST(json_extract(t.meta_json, '$.status_code') AS INTEGER) AS status_code
        FROM turns AS t JOIN sessions AS s ON s.id = t.session_id
        JOIN runs AS r ON r.id = s.run_id
        WHERE s.run_id IN ({placeholders}) ORDER BY s.id, t.turn_index
        """,
        (DEFAULT_STAGE, *run.run_ids),
    )
    rows = list(rows)
    pairs = run_turn_pairs(rows)
    compacted = {
        pairs[row["id"]] for row in rows if row["id"] in pairs and row["is_compaction"]
    }
    repo = Repository(conn)
    sessions = []
    flamegraph = FlameNode(run.label)
    for session_id, group in groupby(
        (row for row in rows if row["id"] not in pairs),
        key=lambda row: row["session_id"],
    ):
        session_rows = [
            dict(row, is_compaction=1) if row["id"] in compacted else row
            for row in group
        ]
        turns = [
            dict(
                row,
                cost_usd=resolve_turn_cost(row, catalog),
                cache_bust_cost_usd=resolve_bust_cost(row, catalog),
            )
            for row in session_rows
            if turn_ids is None or row["id"] in turn_ids
        ]
        if not turns:
            continue
        # A filtered-out compaction still ends the lifetime of earlier blocks.
        boundaries = [row["turn_index"] for row in session_rows if row["is_compaction"]]
        blocks = (
            _cached_lifetimes(repo, db_identity, turns, boundaries)
            if use_cache
            else _lifetimes(repo, turns, boundaries)
        )
        _attribute(turns, blocks, catalog)
        session = SessionBurn(session_id, bool(turns[0]["is_sidechain"]), turns, blocks)
        sessions.append(session)
        total = session.quadratic_tokens
        for block in blocks:
            block.session_percent = 100 * block.quadratic_tokens / total if total else 0
            flamegraph.add(block, (block.stage, block.kind, block.name))
        for turn in turns:
            flamegraph.children.setdefault(turn["stage"], FlameNode(turn["stage"]))

    if flamegraph.quadratic_tokens:
        for session in sessions:
            for block in session.blocks:
                block.run_percent = (
                    100 * block.quadratic_tokens / flamegraph.quadratic_tokens
                )
    return RunBurn(run, sessions, flamegraph)
