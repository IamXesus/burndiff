"""Expose existing workflow analysis over read-only SQLite snapshots."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing
from dataclasses import asdict
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request

from burndiff.analysis.compare import compare, summarize
from burndiff.analysis.detectors import (
    file_reread,
    schema_tax,
    thrashing_loop,
    tool_output_explosion,
)
from burndiff.analysis.quadratic import (
    DEFAULT_STAGE,
    FlameNode,
    RunBurn,
    WorkflowRun,
    analyze_run,
    workflow_runs,
)
from burndiff.ir.db import connect

router = APIRouter(prefix="/api")
type Metric = Literal["quadratic_tokens", "cost_usd", "direct_tokens"]


def _snapshot(request: Request) -> Iterator[sqlite3.Connection]:
    with closing(connect(request.app.state.db, read_only=True)) as conn:
        conn.execute("BEGIN")
        yield conn


Db = Annotated[sqlite3.Connection, Depends(_snapshot)]


def _run_summary(run: WorkflowRun) -> dict:
    return {"id": run.id, **asdict(run)}


def _burn(conn: sqlite3.Connection, run_id: int) -> RunBurn:
    for run in workflow_runs(conn):
        if run_id in run.run_ids:
            return analyze_run(conn, run)
    raise HTTPException(404, "Run not found.")


def _metric_tree(node: FlameNode, field: str) -> dict:
    return {
        "name": node.name,
        "value": getattr(node, field),
        "children": {
            name: _metric_tree(child, field) for name, child in node.children.items()
        },
    }


@router.get("/runs")
def runs(conn: Db) -> list[dict]:
    return [_run_summary(run) for run in workflow_runs(conn)]


@router.get("/runs/{run_id}")
def run_detail(run_id: int, conn: Db) -> dict:
    burn = _burn(conn, run_id)
    metrics, stages = summarize(burn)
    return {
        **_run_summary(burn.run),
        "metrics": asdict(metrics),
        "stages": {name: asdict(metrics) for name, metrics in stages.items()},
        "flamegraph": asdict(burn.flamegraph),
        "findings": _findings(burn),
        "sessions": [
            {
                "id": session.id,
                "is_sidechain": session.is_sidechain,
                "stages": list(dict.fromkeys(turn["stage"] for turn in session.turns)),
            }
            for session in burn.sessions
        ],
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
        SELECT s.id FROM sessions AS s JOIN runs AS r ON r.id = s.run_id
        WHERE s.id = ? AND (r.completed_at IS NOT NULL OR r.source = 'proxy')
        """,
        (session_id,),
    ).fetchone()
    if visible is None:
        raise HTTPException(404, "Session not found.")
    rows = conn.execute(
        """
        SELECT id, turn_index, timestamp, model, input_tokens, output_tokens,
               cached_read_tokens, cache_write_tokens, usage_source, is_compaction,
               cache_bust_confirmed, cache_bust_reason,
               COALESCE(json_extract(meta_json, '$.tags.stage'), ?) AS stage
        FROM turns WHERE session_id = ? ORDER BY turn_index
        """,
        (DEFAULT_STAGE, session_id),
    )
    return {"session_id": session_id, "turns": [dict(row) for row in rows]}


@router.get("/turns/{turn_id}/cache-diff")
def cache_diff(turn_id: int, conn: Db) -> dict:
    row = conn.execute(
        """
        SELECT t.id, t.cache_bust_confirmed, t.cache_bust_reason, t.cache_bust_jsonpath,
               t.cache_bust_diff, t.cache_bust_wasted_tokens, t.cache_bust_cost_usd
        FROM turns AS t JOIN sessions AS s ON s.id = t.session_id
        JOIN runs AS r ON r.id = s.run_id
        WHERE t.id = ? AND (r.completed_at IS NOT NULL OR r.source = 'proxy')
        """,
        (turn_id,),
    ).fetchone()
    if row is None:
        raise HTTPException(404, "Turn not found.")
    payload = dict(row)
    path = row["cache_bust_jsonpath"]
    if path and not path.startswith("$"):
        payload["cache_bust_jsonpath"] = ("$" if path.startswith("[") else "$.") + path
    return payload


@router.get("/runs/{run_id}/findings")
def findings(run_id: int, conn: Db) -> dict:
    return _findings(_burn(conn, run_id))


def _findings(burn: RunBurn) -> dict:
    explosions = sorted(
        tool_output_explosion(burn),
        key=lambda finding: -finding.block.quadratic_tokens,
    )
    return {
        "tool_output_explosion": [
            {
                "stage": item.block.stage,
                "location": item.block.target_path or item.block.tool_name or item.block.kind,
                "preview": item.block.preview,
                "quadratic_tokens": item.block.quadratic_tokens,
                "saved_tokens": item.saved_tokens,
                "saved_cost_usd": item.saved_cost_usd,
            }
            for item in explosions
        ],
        "file_reread": [
            {
                "target_path": item.target_path,
                "count": item.count,
                "stages": list(dict.fromkeys(read.stage for read in item.reads)),
                "post_compaction": item.post_compaction,
                "cross_subagent": item.cross_subagent,
            }
            for item in file_reread(burn)
        ],
        "thrashing_loop": [
            {
                "tool_name": item.tool_name,
                "count": len(item.calls),
                "stage": item.calls[0].stage,
                "repeated_args": item.repeated_args,
            }
            for item in thrashing_loop(burn)
        ],
        "schema_tax": [asdict(item) for item in schema_tax(burn)],
    }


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
