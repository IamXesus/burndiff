"""Expose existing workflow analysis over read-only SQLite snapshots."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from burndiff.analysis.compare import compare, summarize
from burndiff.analysis.detectors import (
    FindingImpact,
    file_reread,
    schema_tax,
    thrashing_loop,
    tool_output_explosion,
)
from burndiff.analysis.pricing import (
    CostAccumulator,
    PricingCatalog,
    load_pricing,
    resolve_bust_cost,
    resolve_turn_cost,
    turn_usage,
    wasted_usd,
)
from burndiff.analysis.quadratic import (
    DEFAULT_STAGE,
    TURN_CONTEXT_SQL,
    TURN_IDENTITY_SQL,
    FlameNode,
    RunBurn,
    WorkflowRun,
    analyze_run,
    dedupe_run_turns,
    run_turn_pairs,
    workflow_runs,
)
from burndiff.ir.db import connect

from .overview import (
    Period,
    bust_budget_tokens,
    overview_budget,
    read_slice,
    summarize_slice,
)
from .trace import bounded, payload_blocks, trace_tree

router = APIRouter(prefix="/api")
type Metric = Literal["quadratic_tokens", "cost_usd", "direct_tokens"]
_TURN_FIELDS = (
    "id",
    "session_id",
    "turn_index",
    "timestamp",
    "provider",
    "model",
    "input_tokens",
    "cached_read_tokens",
    "cache_write_tokens",
    "output_tokens",
    "cache_bust_confirmed",
    "cache_bust_reason",
    "cache_bust_wasted_tokens",
    "is_compaction",
    "usage_source",
)
_TURN_SQL = ", ".join(
    f"t.{field}" for field in (*_TURN_FIELDS, "cost_usd", "cache_bust_cost_usd")
)


def _snapshot(request: Request) -> Iterator[sqlite3.Connection]:
    with closing(connect(request.app.state.db, read_only=True)) as conn:
        conn.execute("BEGIN")
        yield conn


Db = Annotated[sqlite3.Connection, Depends(_snapshot)]


def _run_summary(run: WorkflowRun) -> dict:
    return {"id": run.id, **asdict(run)}


def _lookup_run(conn: sqlite3.Connection, run_id: int) -> WorkflowRun:
    for run in workflow_runs(conn):
        if run_id in run.run_ids:
            return run
    raise HTTPException(404, "Run not found.")


def _burn(conn: sqlite3.Connection, run_id: int) -> RunBurn:
    return analyze_run(conn, _lookup_run(conn, run_id))


def _metric_tree(node: FlameNode, field: str) -> dict:
    return {
        "name": node.name,
        "value": getattr(node, field),
        "children": {
            name: _metric_tree(child, field) for name, child in node.children.items()
        },
    }


@router.get("/runs")
def runs(
    conn: Db,
    source: str | None = None,
    model: str | None = None,
    period: Period = "all",
    hide_noise: bool = False,
    q: str = "",
) -> list[dict]:
    slices, _ = read_slice(
        conn, load_pricing(), source, model, period, hide_noise, q.strip().casefold()
    )
    return [summarize_slice(entry) for entry in slices]


@router.get("/overview")
def overview(
    conn: Db,
    source: str | None = None,
    model: str | None = None,
    period: Period = "all",
    hide_noise: bool = True,
) -> dict:
    catalog = load_pricing()
    slices, facets = read_slice(conn, catalog, source, model, period, hide_noise)
    totals, series = overview_budget(slices, period)
    costs = CostAccumulator()
    saved = 0
    summaries = []
    for entry in slices:
        if not entry.turns:
            continue
        burn = analyze_run(
            conn, entry.run, catalog, turn_ids={row["id"] for row in entry.turns}
        )
        _, _, waste = _findings(burn, total_costs=costs)
        saved += waste["tokens"]
        summaries.append(dict(summarize_slice(entry), waste_tokens=waste["tokens"]))
    return {
        "totals": totals,
        "timeseries": series,
        "facets": facets,
        "top_runs": sorted(
            summaries,
            key=lambda row: (
                row["cost_usd"] is not None,
                row["cost_usd"] or 0,
                row["cache_busts_count"],
                row["waste_tokens"],
            ),
            reverse=True,
        )[:10],
        "problem_runs": sorted(
            (
                row
                for row in summaries
                if row["waste_tokens"] or row["cache_busts_count"]
            ),
            key=lambda row: (
                row["waste_tokens"],
                row["cache_bust_wasted_tokens"],
                row["cache_busts_count"],
            ),
            reverse=True,
        )[:10],
        "waste_summary": _savings_payload(saved, costs),
    }


@router.get("/runs/{run_id}")
def run_detail(run_id: int, conn: Db) -> dict:
    catalog = load_pricing()
    burn = analyze_run(conn, _lookup_run(conn, run_id), catalog)
    metrics, stages = summarize(burn)
    findings, culprits, waste_summary = _findings(burn)
    return {
        **_run_summary(burn.run),
        "metrics": asdict(metrics),
        "stages": {name: asdict(metrics) for name, metrics in stages.items()},
        "flamegraph": asdict(burn.flamegraph),
        "findings": findings,
        "culprits": culprits,
        "waste_summary": waste_summary,
        "budget_breakdown": _budget_breakdown(burn, catalog),
        "sessions": [
            {
                "id": session.id,
                "is_sidechain": session.is_sidechain,
                "stages": list(dict.fromkeys(turn["stage"] for turn in session.turns)),
            }
            for session in burn.sessions
        ],
    }


def _budget_breakdown(burn: RunBurn, catalog: PricingCatalog) -> dict:
    cached = uncached_non_bust = output = bust = 0
    bust_cost = 0.0
    for session in burn.sessions:
        for turn in session.turns:
            budget = bust_budget_tokens(turn)
            cached += turn["cached_read_tokens"]
            uncached_non_bust += (
                turn["input_tokens"] - turn["cached_read_tokens"] - budget
            )
            output += turn["output_tokens"]
            bust += budget
            if bust_cost is not None and turn["cache_bust_confirmed"] == 1:
                cost = wasted_usd(turn["model"], turn_usage(turn), budget, catalog)
                bust_cost = None if cost is None else bust_cost + cost
    return {
        "cached_tokens": cached,
        "uncached_non_bust_tokens": uncached_non_bust,
        "output_tokens": output,
        "bust_budget_tokens": bust,
        "bust_budget_cost_usd": bust_cost,
    }


@router.get("/runs/{run_id}/flamegraph")
def flamegraph(
    run_id: int, conn: Db, stage: str | None = None, metric: Metric = "quadratic_tokens"
) -> dict:
    burn = _burn(conn, run_id)
    root = burn.flamegraph
    if stage is not None:
        root = root.children.get(stage)
        if root is None:
            raise HTTPException(404, "Stage not found.")
    field = "quadratic_cost_usd" if metric == "cost_usd" else metric
    return {"metric": metric, "root": _metric_tree(root, field)}


@router.get("/sessions/{session_id}/timeline")
def timeline(session_id: int, conn: Db) -> dict:
    visible = conn.execute(
        """
        SELECT s.run_id FROM sessions AS s JOIN runs AS r ON r.id = s.run_id
        WHERE s.id = ? AND (r.completed_at IS NOT NULL OR r.source = 'proxy')
        """,
        (session_id,),
    ).fetchone()
    if visible is None:
        raise HTTPException(404, "Session not found.")
    run = _lookup_run(conn, visible["run_id"])
    turns = [turn for turn in _timeline(conn, run) if turn["session_id"] == session_id]
    turns.sort(key=lambda turn: turn["turn_index"])
    return {"session_id": session_id, "turns": turns}


@router.get("/runs/{run_id}/timeline")
def run_timeline(run_id: int, conn: Db) -> dict:
    run = _lookup_run(conn, run_id)
    return {"run_id": run.id, "turns": _timeline(conn, run)}


def _timeline(conn: sqlite3.Connection, run: WorkflowRun) -> list[dict]:
    catalog = load_pricing()
    return [
        dict(_turn_payload(row, catalog), run_turn_number=number)
        for number, row in enumerate(
            dedupe_run_turns(_timeline_rows(conn, run)), start=1
        )
    ]


def _timeline_rows(conn: sqlite3.Connection, run: WorkflowRun) -> list[sqlite3.Row]:
    placeholders = ", ".join("?" for _ in run.run_ids)
    return conn.execute(
        f"""
        SELECT {_TURN_SQL}, s.is_sidechain, t.req_blob_id, {TURN_CONTEXT_SQL}, {TURN_IDENTITY_SQL}
        FROM turns AS t JOIN sessions AS s ON s.id = t.session_id
        JOIN runs AS r ON r.id = s.run_id
        WHERE s.run_id IN ({placeholders})
        ORDER BY CASE stage WHEN 'plan' THEN 0 WHEN 'dev' THEN 1 WHEN 'review' THEN 2
                 ELSE 3 END, stage, s.id, t.turn_index
        """,
        (DEFAULT_STAGE, *run.run_ids),
    ).fetchall()


def _turn_payload(row: sqlite3.Row, catalog: PricingCatalog) -> dict:
    payload = {
        key: row[key] for key in (*_TURN_FIELDS, "is_sidechain", "stage", "latency_ms")
    }
    return dict(
        payload,
        uncached_tokens=row["input_tokens"]
        - row["cached_read_tokens"]
        - row["cache_write_tokens"],
        bust_budget_tokens=bust_budget_tokens(row),
        cost_usd=resolve_turn_cost(row, catalog),
        cache_bust_cost_usd=resolve_bust_cost(row, catalog),
    )


@router.get("/turns/{turn_id}/cache-diff")
def cache_diff(turn_id: int, conn: Db) -> dict:
    return _cache_diff_payload(_cache_diff_row(turn_id, conn), load_pricing())


def _cache_diff_row(turn_id: int, conn: Db) -> sqlite3.Row:
    row = conn.execute(
        f"""
        SELECT {_TURN_SQL}, s.is_sidechain, s.run_id, {TURN_CONTEXT_SQL}, t.cache_bust_jsonpath,
               t.cache_bust_diff, t.req_blob_id, {TURN_IDENTITY_SQL}
        FROM turns AS t JOIN sessions AS s ON s.id = t.session_id
        JOIN runs AS r ON r.id = s.run_id
        WHERE t.id = ? AND (r.completed_at IS NOT NULL OR r.source = 'proxy')
        """,
        (DEFAULT_STAGE, turn_id),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Turn not found.")
    return row


def _cache_diff_payload(row: sqlite3.Row, catalog: PricingCatalog) -> dict:
    payload = _turn_payload(row, catalog)
    path = row["cache_bust_jsonpath"]
    if path and not path.startswith("$"):
        path = ("$" if path.startswith("[") else "$.") + path
    return dict(
        payload, cache_bust_jsonpath=path, cache_bust_diff=row["cache_bust_diff"]
    )


@router.get("/runs/{run_id}/trace")
def run_trace(run_id: int, conn: Db) -> dict:
    run = _lookup_run(conn, run_id)
    burn = analyze_run(conn, run)
    rows = _timeline_rows(conn, run)
    pairs = run_turn_pairs(rows)
    copies = {row["id"]: row for row in rows if row["id"] in pairs}
    waste_blocks: set[int] = set()
    findings, culprits, waste = _findings(burn, waste_blocks)
    return {
        **_run_summary(run),
        "root": trace_tree(conn, burn, pairs, copies, waste_blocks),
        "findings": findings,
        "culprits": culprits,
        "waste_summary": waste,
        "flamegraph": asdict(burn.flamegraph),
    }


@router.get("/turns/{turn_id}/detail")
def turn_detail(turn_id: int, conn: Db) -> dict:
    row = _cache_diff_row(turn_id, conn)
    run = _lookup_run(conn, row["run_id"])
    pairs = run_turn_pairs(_timeline_rows(conn, run))
    duplicate_id = next(
        (copy for copy, canonical in pairs.items() if canonical == turn_id), None
    )
    duplicate = (
        _cache_diff_row(duplicate_id, conn) if duplicate_id is not None else None
    )
    usage = _cache_diff_payload(row, load_pricing())
    path = usage.pop("cache_bust_jsonpath")
    diff = usage.pop("cache_bust_diff")
    return {
        "overview": dict(
            usage,
            source=row["source"],
            context_id=row["legacy_context_id"]
            or (duplicate["legacy_context_id"] if duplicate is not None else None),
        ),
        "blocks": payload_blocks(conn, row, duplicate_id),
        "cache_diff": {
            "json_path": bounded(path) if path else None,
            "unified_diff": bounded(diff) if diff else None,
        },
    }


@router.get("/runs/{run_id}/findings")
def findings(run_id: int, conn: Db) -> dict:
    payload, _, _ = _findings(_burn(conn, run_id))
    return payload


def _impact_payload(item: FindingImpact) -> dict:
    return {
        "saved_tokens": item.saved_tokens,
        "saved_cost_usd": item.saved_cost_usd,
        "stage": item.stage,
        "stages": item.stages,
        "turns": item.turns,
        "preview": item.preview,
        "category": item.category,
    }


def _waste_summary(
    burn: RunBurn, savings: dict[int, int], total_costs: CostAccumulator | None
) -> dict:
    saved_tokens = priced = unpriced = 0
    known_cost = 0.0
    for session in burn.sessions:
        ranges = []
        for block in session.blocks:
            if tokens := savings.get(id(block), 0):
                saved_tokens += tokens
                known_cost += block.quadratic_cost_usd * (
                    tokens / block.quadratic_tokens
                )
                ranges.append((block.first_seen_turn, block.last_seen_turn))
        if not ranges:
            continue
        windows = iter(ranges)  # Session blocks are ordered by first_seen_turn.
        interval = next(windows, None)
        end = -1
        for turn in session.turns:
            index = turn["turn_index"]
            while interval is not None and interval[0] <= index:
                end = max(end, interval[1])
                interval = next(windows, None)
            if index <= end:
                if turn["cost_usd"] is None:
                    unpriced += 1
                else:
                    priced += 1
    costs = CostAccumulator()
    costs.add_cost(known_cost, turns=priced)
    costs.add_cost(None, turns=unpriced)
    if total_costs is not None:
        total_costs.add_cost(known_cost, turns=priced)
        total_costs.add_cost(None, turns=unpriced)
    return _savings_payload(saved_tokens, costs)


def _savings_payload(saved_tokens: int, costs: CostAccumulator) -> dict:
    return {
        "tokens": saved_tokens,
        "cost_usd": costs.cost_usd,
        "unpriced_turns": costs.unpriced_turns,
        "cost_partial": costs.cost_partial,
    }


def _findings(
    burn: RunBurn,
    waste_blocks: set[int] | None = None,
    *,
    total_costs: CostAccumulator | None = None,
) -> tuple[dict, list[dict], dict]:
    explosions = sorted(
        tool_output_explosion(burn),
        key=lambda finding: -finding.block.quadratic_tokens,
    )
    rereads = file_reread(burn)
    loops = thrashing_loop(burn)
    schemas = schema_tax(burn)
    payload = {
        "tool_output_explosion": [
            {
                "stage": item.block.stage,
                "location": item.block.name,
                "category": item.block.category,
                "preview": item.block.preview,
                "quadratic_tokens": item.block.quadratic_tokens,
                "saved_tokens": item.saved_tokens,
                "saved_cost_usd": item.saved_cost_usd,
                "direct_tokens": item.direct_tokens,
                "turns": item.turns,
                "first_seen_turn": item.first_seen_turn,
                "last_seen_turn": item.last_seen_turn,
                "session_percent": item.session_percent,
                "run_percent": item.run_percent,
            }
            for item in explosions
        ],
        "file_reread": [
            {
                "target_path": item.target_path,
                "count": item.count,
                "post_compaction": item.post_compaction,
                "cross_subagent": item.cross_subagent,
                **_impact_payload(item),
            }
            for item in rereads
        ],
        "thrashing_loop": [
            {
                "tool_name": item.tool_name,
                "count": len(item.calls),
                "repeated_args": item.repeated_args,
                **_impact_payload(item),
            }
            for item in loops
        ],
        "schema_tax": [
            {
                "session_id": item.session_id,
                "input_percent": item.input_percent,
                "unused_tools": item.unused_tools,
                **_impact_payload(item),
            }
            for item in schemas
        ],
    }
    tags: dict[int, list[str]] = {}
    savings: dict[int, int] = {}

    for item in explosions:
        key = id(item.block)
        tags[key] = ["tool_output_explosion"]
        savings[key] = item.saved_tokens
    for name, items, block_field in (
        ("file_reread", rereads, "reads"),
        ("thrashing_loop", loops, "calls"),
        ("schema_tax", schemas, "schemas"),
    ):
        for item in items:
            for block in getattr(item, block_field):
                tags.setdefault(id(block), []).append(name)
            for block in item.saved_blocks:
                savings[id(block)] = block.quadratic_tokens

    blocks = sorted(
        (block for session in burn.sessions for block in session.blocks),
        key=lambda block: (
            -block.quadratic_tokens,
            block.stage,
            block.category,
            block.name,
        ),
    )
    if waste_blocks is not None:
        waste_blocks.update(key for key, tokens in savings.items() if tokens)
    culprits = [
        {
            "stage": block.stage,
            "category": block.category,
            "name": block.name,
            "direct_tokens": block.direct_tokens,
            "turns_alive": block.turns_alive,
            "quadratic_tokens": block.quadratic_tokens,
            "quadratic_cost_usd": block.quadratic_cost_usd
            if block.cost_known
            else None,
            "run_percent": block.run_percent,
            "tags": tags.get(id(block), []),
        }
        for block in blocks
    ]
    return payload, culprits, _waste_summary(burn, savings, total_costs)


@router.get("/compare")
def compare_workflows(
    conn: Db,
    a: Annotated[str, Query(min_length=1)],
    b: Annotated[str, Query(min_length=1)],
    flow: str | None = None,
) -> dict:
    try:
        return compare(conn, a, b, flow, include_flamegraphs=True)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
