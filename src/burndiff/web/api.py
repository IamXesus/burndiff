"""Expose workflow analysis over SQLite snapshots."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import asdict
from datetime import date
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import JSONResponse

from burndiff.analysis.cohorts import Selection, compare_cohorts
from burndiff.analysis.compare import Metrics, compare, summarize
from burndiff.analysis.findings import _findings
from burndiff.analysis.overview import (
    Period,
    bust_budget_tokens,
    read_slice,
    summarize_slice,
    timestamp,
)
from burndiff.analysis.pricing import (
    PricingCatalog,
    load_pricing,
    resolve_bust_cost,
    resolve_turn_cost,
    turn_usage,
    wasted_usd,
)
from burndiff.analysis.problems import CACHE_REASONS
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
from burndiff.analysis.read_model import (
    query_meta,
    query_overview,
    query_runs,
    refresh_read_model,
)
from burndiff.ir.configuration import CONFIG_SQL, snapshot
from burndiff.ir.db import connect

from .context import turn_context
from .export import evidence_export
from .tools import tool_profile
from .trace import bounded, operation_page, payload_blocks, replay_activity, trace_tree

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
    request: Request = None,
) -> list[dict]:
    q = q.strip().casefold()
    if request is not None:
        return JSONResponse(
            query_runs(
                conn, load_pricing(), source, model, period, hide_noise, q,
                refresh=getattr(request.app.state, "schedule_refresh", None),
            )
        )
    slices, _ = read_slice(
        conn, load_pricing(), source, model, period, hide_noise, q
    )
    return [summarize_slice(entry) for entry in slices]


@router.get("/outcomes/task")
def task_outcome(conn: Db, task_id: str) -> dict:
    from burndiff.analysis.outcomes import report

    for tree in report(conn)["trees"]:
        if any(node["task_id"] == task_id for node in tree["tasks"]):
            return {
                "root_id": tree["root_id"], "state": tree["state"],
                "known_usd": tree["known_usd"], "priced": tree["priced"],
                "calls": tree["calls"], "partial": bool(tree["issues"]),
                "rework_usd": tree["returns"]["known_usd"],
                "tasks": [
                    {
                        "task_id": node["task_id"],
                        "attempts": sum(visit["id"] is not None for visit in node["attempts"]),
                        "known_usd": node["known_usd"],
                    }
                    for node in tree["tasks"]
                ],
            }
    raise HTTPException(404, "No matching task")


@router.get("/outcomes")
def outcomes(conn: Db, request: Request) -> dict:
    from burndiff.analysis.outcomes import report

    result = report(conn)
    result["connection"] = {
        "sidecar": getattr(request.app.state, "kandev", "not_monitored"),
        "producer": "unknown",
        "direct": False,
    }
    return result


@router.get("/meta")
def meta(conn: Db, request: Request) -> dict:
    result = query_meta(conn, load_pricing())
    if conn.execute(
        "SELECT 1 FROM sqlite_master WHERE name='outcome_snapshots'"
    ).fetchone() and conn.execute(
        "SELECT 1 FROM outcome_snapshots WHERE identity GLOB 'task:*' LIMIT 1"
    ).fetchone():
        result["has_outcomes"] = True
    if getattr(request.app.state, "local", False):
        result["local"] = True
    return result


@router.get("/overview", response_model=dict)
def overview(
    conn: Db,
    request: Request,
    source: str | None = None,
    model: str | None = None,
    period: Period = "all",
    hide_noise: bool = True,
) -> JSONResponse:
    catalog = load_pricing()
    db = request.app.state.db
    refresh_read_model(db, catalog)
    return JSONResponse(query_overview(conn, catalog, source, model, period, hide_noise, db=db))


@router.get("/tools")
def tools(
    conn: Db,
    source: str | None = None,
    model: str | None = None,
    period: Period = "all",
    hide_noise: bool = True,
) -> dict:
    return tool_profile(conn, source, model, period, hide_noise)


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


_TURN_ORDER = """CASE stage WHEN 'plan' THEN 0 WHEN 'dev' THEN 1 WHEN 'review' THEN 2
                 ELSE 3 END, stage, session_id, turn_index"""
_REPLAY_ORDER = "julianday(timestamp) ASC NULLS LAST, session_id, turn_index, id"


def _timeline_sql(run: WorkflowRun) -> str:
    placeholders = ", ".join("?" for _ in run.run_ids)
    return f"""
        SELECT {_TURN_SQL}, s.is_sidechain, t.req_blob_id, {TURN_CONTEXT_SQL}, {TURN_IDENTITY_SQL}, {CONFIG_SQL},
               CAST(json_extract(t.meta_json, '$.status_code') AS INTEGER) AS status_code
        FROM turns AS t JOIN sessions AS s ON s.id = t.session_id
        JOIN runs AS r ON r.id = s.run_id
        WHERE s.run_id IN ({placeholders})
        """


def _timeline_rows(conn: sqlite3.Connection, run: WorkflowRun) -> list[sqlite3.Row]:
    return conn.execute(
        f"{_timeline_sql(run)} ORDER BY {_TURN_ORDER}",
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


@router.get("/runs/{run_id}/summary")
def run_summary(run_id: int, conn: Db) -> dict:
    run = _lookup_run(conn, run_id)
    catalog = load_pricing()
    metrics = Metrics()
    rows = conn.execute(_timeline_sql(run), (DEFAULT_STAGE, *run.run_ids))
    for row in (
        dedupe_run_turns(rows) if {"codex", "proxy"}.issubset(run.sources) else rows
    ):
        metrics.add_turn(_turn_payload(row, catalog))
    return {
        "id": run.id,
        "label": run.label,
        "sources": run.sources,
        "turns": metrics.turns,
        "total_tokens": metrics.total_tokens,
        "cost_usd": metrics.cost_usd,
        "cost_partial": metrics.cost_partial,
    }


def _turn_window(conn, run, offset, limit, turn_id):
    sql = _timeline_sql(run)
    params = (DEFAULT_STAGE, *run.run_ids)
    ordered = f"SELECT * FROM ({sql}) ORDER BY {_REPLAY_ORDER}"
    if {"codex", "proxy"}.issubset(run.sources):
        rows = conn.execute(ordered, params).fetchall()
        pairs = run_turn_pairs(rows)
        copies = {pairs[row["id"]]: row for row in rows if row["id"] in pairs}
        canonical = [row for row in rows if row["id"] not in pairs]
        if turn_id is not None:
            turn_id = pairs.get(turn_id, turn_id)
            index = next(
                (i for i, row in enumerate(canonical) if row["id"] == turn_id),
                len(canonical),
            )
            offset = index // limit * limit
        return (
            canonical[offset : offset + limit],
            len(canonical),
            offset,
            turn_id,
            copies,
        )

    total = conn.execute(f"SELECT COUNT(*) FROM ({sql})", params).fetchone()[0]
    if turn_id is not None:
        position = conn.execute(
            f"""SELECT pos FROM (
                    SELECT id, ROW_NUMBER() OVER (ORDER BY {_REPLAY_ORDER}) - 1 AS pos FROM ({sql})
                ) WHERE CAST(id AS TEXT) = ?""",
            (*params, str(turn_id)),
        ).fetchone()
        if position is None:
            raise HTTPException(404, "Turn not found in this run.")
        offset = position[0] // limit * limit
    rows = conn.execute(
        f"{ordered} LIMIT ? OFFSET ?",
        (*params, limit, min(total, offset)),
    ).fetchall()
    return rows, total, offset, turn_id, {}


_TARGET = Query(pattern=r"^(turn:\d+|op:\d+:\d+)$", max_length=48)


@router.get("/runs/{run_id}/evidence")
def run_evidence(
    run_id: int,
    conn: Db,
    offset: Annotated[int, Query(ge=0)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    target: Annotated[str | None, _TARGET] = None,
    op_offset: Annotated[int, Query(ge=0)] = 0,
    preview: bool = False,
) -> dict:
    if preview and not (target and target.startswith("op:")):
        raise HTTPException(422, "Preview requires an operation target.")
    run = _lookup_run(conn, run_id)
    turn_id = int(target.split(":")[1]) if target else None
    rows, total, offset, turn_id, copies = _turn_window(
        conn, run, offset, limit, turn_id
    )
    operations = None
    selected = None
    if target:
        kind, requested, *position = target.split(":")
        row = next((row for row in rows if row["id"] == turn_id), None)
        if row is None:
            raise HTTPException(404, "Turn not found in this run.")
        duplicate = copies.get(turn_id)
        previous = None
        if row["req_blob_id"] and not (
            row["is_compaction"] or (duplicate and duplicate["is_compaction"])
        ):
            previous = conn.execute(
                f"""{_timeline_sql(run)} AND t.session_id = ? AND t.turn_index < ?
                    ORDER BY t.turn_index DESC LIMIT 1""",
                (DEFAULT_STAGE, *run.run_ids, row["session_id"], row["turn_index"]),
            ).fetchone()
        operations, index = operation_page(
            conn,
            row,
            previous,
            duplicate["id"] if duplicate else None,
            op_offset,
            limit,
            target_index=int(position[0]) if position else None,
            from_copy=int(requested) != turn_id,
            preview=preview,
        )
        if operations is None or (index is not None and index >= operations["total"]):
            raise HTTPException(404, "Operation not found in this turn.")
        selected = f"{kind}:{turn_id}" + (f":{index}" if index is not None else "")
    catalog = load_pricing()
    turns = []
    activity = replay_activity(conn, rows, copies)
    for row in rows:
        duplicate = copies.get(row["id"])
        events = activity[row["id"]]
        date = timestamp(row["timestamp"])
        duration = row["latency_ms"]
        status = row["status_code"] or 0
        reason = row["cache_bust_reason"]
        selected_error = (
            turn_id == row["id"]
            and operations
            and any(op["is_error"] for op in operations["items"])
        )
        turns.append(
            {
                "id": f"turn:{row['id']}",
                "type": "turn",
                "label": str(row["turn_index"] + 1),
                "turn_id": row["id"],
                "turn_index": row["turn_index"],
                "session_id": row["session_id"],
                "source": row["source"],
                "usage_source": row["usage_source"],
                "paired_copy": duplicate is not None,
                "stage": row["stage"],
                "model": row["model"],
                "snapshot": snapshot(row, duplicate),
                "timestamp": date.isoformat() if date else None,
                "duration_ms": duration
                if type(duration) is int and duration >= 0
                else None,
                "status_code": status if 100 <= status <= 599 else None,
                "activity": events,
                "total_tokens": row["input_tokens"] + row["output_tokens"],
                "cost_usd": resolve_turn_cost(row, catalog),
                "cache_bust": bool(row["cache_bust_confirmed"]),
                "cache_reason": reason if reason in CACHE_REASONS else None,
                "is_compaction": bool(
                    row["is_compaction"] or (duplicate and duplicate["is_compaction"])
                ),
                "is_error": 400 <= status <= 599
                or bool(selected_error)
                or any(event["is_error"] for event in events),
                "children": [],
            }
        )
    return {
        "id": run.id,
        "total": total,
        "offset": offset,
        "limit": limit,
        "turns": turns,
        "target": selected,
        "operations": operations,
    }


@router.get("/runs/{run_id}/evidence/export")
def export_selection(run_id: int, conn: Db, target: Annotated[str, _TARGET]):
    page = run_evidence(
        run_id, conn, target=target, limit=1 if target.startswith("op:") else 30
    )
    return JSONResponse(
        evidence_export(page),
        headers={
            "Content-Disposition": 'attachment; filename="burndiff-evidence-v1.json"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/runs/{run_id}/context")
def run_context(run_id: int, turn_id: int, conn: Db) -> dict:
    run = _lookup_run(conn, run_id)
    rows = _timeline_rows(conn, run)
    pairs = run_turn_pairs(rows)
    canonical = pairs.get(turn_id, turn_id)
    selected = next((row for row in rows if row["id"] == canonical), None)
    if selected is None:
        raise HTTPException(404, "Turn not found in this run.")
    copies = {pairs[row["id"]]: row for row in rows if row["id"] in pairs}
    session = sorted(
        (
            row
            for row in rows
            if row["session_id"] == selected["session_id"] and row["id"] not in pairs
        ),
        key=lambda row: row["turn_index"],
    )
    return turn_context(conn, session, selected, copies)


@router.get("/runs/{run_id}/trace")
def run_trace(run_id: int, conn: Db) -> dict:
    run = _lookup_run(conn, run_id)
    catalog = load_pricing()
    burn = analyze_run(conn, run, catalog)
    rows = _timeline_rows(conn, run)
    pairs = run_turn_pairs(rows)
    copies = {row["id"]: row for row in rows if row["id"] in pairs}
    evidence = {}
    findings, culprits, waste = _findings(burn, evidence)
    root, problems = trace_tree(conn, burn, pairs, copies, evidence, catalog)
    for group in findings.values():
        for finding in group:
            finding.pop("preview", None)
    return {
        **_run_summary(run),
        "root": root,
        "problems": problems,
        "findings": findings,
        "culprits": culprits,
        "waste_summary": waste,
        "flamegraph": asdict(burn.flamegraph),
    }


@router.get("/turns/{turn_id}/detail")
def turn_detail(turn_id: int, conn: Db, previews: bool = True) -> dict:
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
        "blocks": payload_blocks(conn, row, duplicate_id, previews=previews),
        "cache_diff": {
            "json_path": bounded(path) if path else None,
            "unified_diff": bounded(diff) if diff else None,
        },
    }


@router.get("/runs/{run_id}/findings")
def findings(run_id: int, conn: Db) -> dict:
    payload, _, _ = _findings(_burn(conn, run_id))
    return payload


@router.get("/cohorts")
def cohorts(
    conn: Db,
    a_from: date | None = None,
    a_to: date | None = None,
    a_source: str | None = None,
    a_model: str | None = None,
    a_project: str | None = None,
    a_config: str | None = None,
    b_from: date | None = None,
    b_to: date | None = None,
    b_source: str | None = None,
    b_model: str | None = None,
    b_project: str | None = None,
    b_config: str | None = None,
) -> dict:
    left = Selection(a_from, a_to, a_source, a_model, a_project, a_config)
    right = Selection(b_from, b_to, b_source, b_model, b_project, b_config)
    if any(side.start and side.end and side.start > side.end for side in (left, right)):
        raise HTTPException(422, "Start date must not follow end date.")
    return compare_cohorts(conn, left, right)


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
