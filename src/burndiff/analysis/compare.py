"""Summarize workflow runs and compare their usage distributions."""

import sqlite3
from collections import defaultdict
from dataclasses import asdict, dataclass
from math import floor
from statistics import median

from .detectors import file_reread
from .pricing import load_pricing
from .quadratic import (
    TOOL_OUTPUTS,
    FlameNode,
    RunBurn,
    WorkflowRun,
    analyze_run,
    workflow_runs,
)


@dataclass
class Metrics:
    total_tokens: int = 0
    input_tokens: int = 0
    cached_tokens: int = 0
    uncached_tokens: int = 0
    cache_write_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = 0.0
    cache_hit_percent: float = 0
    quadratic_tool_tokens: int = 0
    quadratic_tool_waste_tokens: int = 0
    turns: int = 0
    re_reads: int = 0
    cache_busts_count: int = 0
    cache_bust_wasted_tokens: int = 0
    cache_bust_cost_usd: float | None = 0.0

    def add_turn(self, turn: dict) -> None:
        self.turns += 1
        self.input_tokens += turn["input_tokens"]
        self.output_tokens += turn["output_tokens"]
        self.total_tokens = self.input_tokens + self.output_tokens
        self.cached_tokens += turn["cached_read_tokens"]
        self.cache_write_tokens += turn["cache_write_tokens"]
        self.uncached_tokens = (
            self.input_tokens - self.cached_tokens - self.cache_write_tokens
        )
        self.cache_hit_percent = (
            100 * self.cached_tokens / self.input_tokens if self.input_tokens else 0
        )
        if turn["cache_bust_confirmed"] == 1:
            self.cache_busts_count += 1
            self.cache_bust_wasted_tokens += turn["cache_bust_wasted_tokens"] or 0
            if (
                self.cache_bust_cost_usd is not None
                and turn["cache_bust_cost_usd"] is not None
            ):
                self.cache_bust_cost_usd += turn["cache_bust_cost_usd"]
            else:
                self.cache_bust_cost_usd = None
        if self.cost_usd is not None and turn["cost_usd"] is not None:
            self.cost_usd += turn["cost_usd"]
        else:
            self.cost_usd = None


def summarize(run: RunBurn) -> tuple[Metrics, dict[str, Metrics]]:
    total = Metrics()
    stages: defaultdict[str, Metrics] = defaultdict(Metrics)
    for session in run.sessions:
        for turn in session.turns:
            total.add_turn(turn)
            stages[turn["stage"]].add_turn(turn)
        for block in session.blocks:
            if block.kind in TOOL_OUTPUTS:
                waste = block.quadratic_tokens - block.direct_tokens
                for metrics in (total, stages[block.stage]):
                    metrics.quadratic_tool_tokens += block.quadratic_tokens
                    metrics.quadratic_tool_waste_tokens += waste

    for finding in file_reread(run):
        for read in finding.reads[1:]:
            stages[read.stage].re_reads += 1
            total.re_reads += 1
    return total, dict(stages)


def _select(
    runs: list[WorkflowRun],
    a: str,
    b: str,
    flow: str | None,
) -> tuple[str | None, list[WorkflowRun], list[WorkflowRun]]:
    eligible = [run for run in runs if flow is None or run.flow == flow]
    pools = []
    selected_ids = []
    for ref in (a, b):
        run_id = int(ref) if ref.isdecimal() else None
        by_id = [run for run in eligible if run_id in run.run_ids]
        matches = by_id or [run for run in eligible if run.version == ref]
        if not matches:
            raise ValueError(
                f"No runs found for {ref!r}" + (f" in flow {flow!r}." if flow else ".")
            )
        pools.append(matches)
        selected_ids.append(bool(by_id))
    left, right = pools
    if flow is not None or all(selected_ids):
        return (
            flow or (left[0].flow if left[0].flow == right[0].flow else None),
            left,
            right,
        )

    common = {run.flow for run in left} & {run.flow for run in right}
    if len(common) != 1:
        raise ValueError(
            "The references do not identify one common workflow. Specify --flow."
        )
    resolved = next(iter(common))
    return (
        resolved,
        [run for run in left if run.flow == resolved],
        [run for run in right if run.flow == resolved],
    )


type Number = int | float
type Stats = dict[str, Number | None]
type MetricValue = Number | Stats | None


def _stats(values: list[Number | None], grouped: bool) -> MetricValue:
    if not grouped:
        return values[0]
    if None in values:
        return {"median": None, "p90": None}
    ordered = sorted(value for value in values if value is not None)
    rank = (len(ordered) - 1) * 0.9
    start = floor(rank)
    p90 = ordered[start] + (
        ordered[min(start + 1, len(ordered) - 1)] - ordered[start]
    ) * (rank - start)
    return {"median": median(ordered), "p90": p90}


def _metric_rows(samples: list[Metrics], grouped: bool) -> dict[str, MetricValue]:
    rows = [asdict(metrics) for metrics in samples]
    return {name: _stats([row[name] for row in rows], grouped) for name in rows[0]}


def _subtract(left: Number | None, right: Number | None) -> Number | None:
    return right - left if left is not None and right is not None else None


def _delta(left: MetricValue, right: MetricValue) -> MetricValue:
    if isinstance(left, dict) and isinstance(right, dict):
        return {key: _subtract(left[key], right[key]) for key in left}
    assert not isinstance(left, dict) and not isinstance(right, dict)
    return _subtract(left, right)


def _compare_metrics(left: list[Metrics], right: list[Metrics], grouped: bool) -> dict:
    a = _metric_rows(left, grouped)
    b = _metric_rows(right, grouped)
    return {"a": a, "b": b, "delta": {name: _delta(a[name], b[name]) for name in a}}


def _nodes(root: FlameNode, path: tuple[str, ...] = ()):
    for name, child in root.children.items():
        key = (*path, name)
        yield key, child
        yield from _nodes(child, key)


def _top_deltas(
    left: list[RunBurn], right: list[RunBurn], *, leaf_only: bool = False
) -> list[dict]:
    a = [dict(_nodes(run.flamegraph)) for run in left]
    b = [dict(_nodes(run.flamegraph)) for run in right]
    paths = {path for sample in a + b for path in sample}
    empty = FlameNode("")
    deltas = []
    for path in paths:
        if leaf_only and len(path) != 3:
            continue
        before = [sample.get(path, empty) for sample in a]
        after = [sample.get(path, empty) for sample in b]
        tokens = median(node.quadratic_tokens for node in after) - median(
            node.quadratic_tokens for node in before
        )
        direct = median(node.direct_tokens for node in after) - median(
            node.direct_tokens for node in before
        )
        usd = median(node.quadratic_cost_usd for node in after) - median(
            node.quadratic_cost_usd for node in before
        )
        if tokens or direct or usd:
            delta = {
                "path": path,
                "direct_tokens": direct,
                "quadratic_tokens": tokens,
                "quadratic_cost_usd": usd,
            }
            if leaf_only:
                stage, category, name = path
                if category == "msg" and name == "system":
                    category = "system"
                delta.update(
                    path=(stage, category, name),
                    stage=stage,
                    category=category,
                    name=name,
                )
                if not all(node.cost_known for node in (*before, *after)):
                    delta["quadratic_cost_usd"] = None
            deltas.append(delta)
    return sorted(
        deltas,
        key=lambda node: (
            -abs(node["quadratic_tokens"]),
            -abs(node["quadratic_cost_usd"] or 0),
            node["path"],
        ),
    )[:10]


def _sum_flamegraphs(nodes: list[FlameNode], name: str) -> FlameNode:
    children = defaultdict(list)
    for node in nodes:
        for key, child in node.children.items():
            children[key].append(child)
    return FlameNode(
        name,
        direct_tokens=sum(node.direct_tokens for node in nodes),
        quadratic_tokens=sum(node.quadratic_tokens for node in nodes),
        quadratic_cost_usd=sum(node.quadratic_cost_usd for node in nodes),
        children={key: _sum_flamegraphs(group, key) for key, group in children.items()},
        cost_known=all(node.cost_known for node in nodes),
    )


def compare(
    conn: sqlite3.Connection,
    a_ref: str,
    b_ref: str,
    flow: str | None = None,
    *,
    include_flamegraphs: bool = False,
) -> dict:
    flow, a_runs, b_runs = _select(workflow_runs(conn), a_ref, b_ref, flow)
    catalog = load_pricing()
    reports = {
        run.id: analyze_run(conn, run, catalog)
        for run in {run.id: run for run in (*a_runs, *b_runs)}.values()
    }
    left, right = ([reports[run.id] for run in group] for group in (a_runs, b_runs))
    a_metrics, a_stages = zip(*(summarize(run) for run in left), strict=True)
    b_metrics, b_stages = zip(*(summarize(run) for run in right), strict=True)
    grouped = len(left) > 1 or len(right) > 1
    comparison = _compare_metrics(a_metrics, b_metrics, grouped)
    stages = sorted({stage for sample in (*a_stages, *b_stages) for stage in sample})
    result = {
        "flow": flow,
        "mode": "group" if grouped else "single",
        "a_ref": a_ref,
        "b_ref": b_ref,
        "a_run_ids": [run.id for run in a_runs],
        "b_run_ids": [run.id for run in b_runs],
        **comparison,
        "stages": {
            stage: _compare_metrics(
                [sample.get(stage, Metrics()) for sample in a_stages],
                [sample.get(stage, Metrics()) for sample in b_stages],
                grouped,
            )
            for stage in stages
        },
        "flamegraph_deltas": _top_deltas(left, right),
        "top_drivers": _top_deltas(left, right, leaf_only=True),
    }
    if include_flamegraphs:
        result["flamegraphs"] = {
            side: asdict(
                runs[0].flamegraph
                if len(runs) == 1
                else _sum_flamegraphs([run.flamegraph for run in runs], ref)
            )
            for side, runs, ref in (("a", left, a_ref), ("b", right, b_ref))
        }
    return result
