"""Read and aggregate the lightweight workflow slice used by the dashboard."""

import sqlite3
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Literal

from burndiff.analysis.compare import Metrics
from burndiff.analysis.pricing import (
    PricingCatalog,
    resolve_bust_cost,
    resolve_turn_cost,
)
from burndiff.analysis.quadratic import (
    DEFAULT_STAGE,
    TURN_CONTEXT_SQL,
    TURN_IDENTITY_SQL,
    WORKFLOW_RUNS_SQL,
    WorkflowRun,
    group_workflow_runs,
    run_turn_pairs,
)
from burndiff.ir.configuration import CONFIG_SQL

type Period = Literal["24h", "7d", "30d", "all"]


def timestamp(value: str | None) -> datetime | None:
    if value is None:
        return None
    try:
        date = datetime.fromisoformat(value)
    except ValueError:
        return None
    return date.astimezone(UTC) if date.tzinfo else date.replace(tzinfo=UTC)


def bust_budget_tokens(turn) -> int:
    if turn["cache_bust_confirmed"] != 1:
        return 0
    return min(
        turn["cache_bust_wasted_tokens"] or 0,
        turn["input_tokens"] - turn["cached_read_tokens"],
    )


@dataclass
class RunSlice:
    run: WorkflowRun
    turns: list[dict]
    created_at: str
    is_single_turn: bool


@dataclass
class Budget:
    metrics: Metrics = field(default_factory=Metrics)
    bust_budget_tokens: int = 0

    def add(self, turn: dict) -> None:
        self.metrics.add_turn(turn)
        self.bust_budget_tokens += bust_budget_tokens(turn)

    def merge(self, other: "Budget") -> None:
        target, source = self.metrics, other.metrics
        target.add_cost(source.cost_usd, turns=source.turns - source.unpriced_turns)
        target.add_cost(None, turns=source.unpriced_turns)
        target.input_tokens += source.input_tokens
        target.output_tokens += source.output_tokens
        target.cached_tokens += source.cached_tokens
        target.cache_write_tokens += source.cache_write_tokens
        target.cache_busts_count += source.cache_busts_count
        target.cache_bust_wasted_tokens += source.cache_bust_wasted_tokens
        if target.cache_bust_cost_usd is not None and source.cache_bust_cost_usd is not None:
            target.cache_bust_cost_usd += source.cache_bust_cost_usd
        else:
            target.cache_bust_cost_usd = None
        self.bust_budget_tokens += other.bust_budget_tokens

    def encode(self) -> list:
        m = self.metrics
        return [
            m.turns, m.cost_usd, m.unpriced_turns, m.input_tokens, m.output_tokens,
            m.cached_tokens, m.cache_write_tokens, m.cache_busts_count,
            m.cache_bust_wasted_tokens, m.cache_bust_cost_usd, self.bust_budget_tokens,
        ]

    @classmethod
    def decode(cls, value: list) -> "Budget":
        turns, cost, unknown, inp, out, cached, write, busts, lost, bust_cost, budget = value
        return cls(
            Metrics(
                turns=turns, cost_usd=cost, unpriced_turns=unknown,
                cost_partial=0 < unknown < turns, input_tokens=inp, output_tokens=out,
                cached_tokens=cached, cache_write_tokens=write, cache_busts_count=busts,
                cache_bust_wasted_tokens=lost, cache_bust_cost_usd=bust_cost,
            ),
            budget,
        )

    def payload(self) -> dict:
        m = self.metrics
        return {
            "turns": m.turns,
            "cost_usd": m.cost_usd,
            "unpriced_turns": m.unpriced_turns,
            "cost_partial": m.cost_partial,
            "input_tokens": m.input_tokens,
            "output_tokens": m.output_tokens,
            "total_tokens": m.input_tokens + m.output_tokens,
            "cached_tokens": m.cached_tokens,
            "cache_write_tokens": m.cache_write_tokens,
            "uncached_tokens": m.input_tokens - m.cached_tokens - m.cache_write_tokens,
            "cache_hit_percent": 100 * m.cached_tokens / m.input_tokens if m.input_tokens else 0,
            "cache_busts_count": m.cache_busts_count,
            "cache_bust_wasted_tokens": m.cache_bust_wasted_tokens,
            "cache_bust_cost_usd": m.cache_bust_cost_usd,
            "bust_budget_tokens": self.bust_budget_tokens,
            "uncached_non_bust_tokens": self.metrics.input_tokens
            - self.metrics.cached_tokens
            - self.bust_budget_tokens,
        }


_SLICE_SQL = f"""
        WITH visible AS MATERIALIZED ({WORKFLOW_RUNS_SQL})
        SELECT r.id AS member_id, r.label, r.source_key, r.created_at,
               r.kandev_task_id, r.run_kind, r.label_priority, r.tags,
               t.id, t.session_id, t.turn_index, t.timestamp, t.provider, t.model, t.is_compaction,
               json_extract(t.meta_json, '$.request_truncated') AS request_truncated,
               json_extract(t.meta_json, '$.response_truncated') AS response_truncated,
               t.input_tokens, t.cached_read_tokens, t.cache_write_tokens, t.output_tokens,
               t.usage_source, t.cost_usd, t.cache_bust_confirmed, {CONFIG_SQL},
               t.cache_bust_wasted_tokens, t.cache_bust_cost_usd, t.req_blob_id,
               {TURN_CONTEXT_SQL}, {TURN_IDENTITY_SQL}
        FROM visible AS r LEFT JOIN sessions AS s ON s.run_id = r.id
        LEFT JOIN turns AS t ON t.session_id = s.id

"""


def workflow_turns(conn: sqlite3.Connection, run: WorkflowRun) -> list:
    placeholders = ", ".join("?" for _ in run.run_ids)
    return list(conn.execute(
        f"""
        SELECT t.id, t.session_id, t.turn_index, t.timestamp, t.provider, t.model,
               s.run_id AS member_id, t.is_compaction,
               json_extract(t.meta_json, '$.request_truncated') AS request_truncated,
               json_extract(t.meta_json, '$.response_truncated') AS response_truncated,
               t.input_tokens, t.cached_read_tokens, t.cache_write_tokens, t.output_tokens,
               t.usage_source, t.cost_usd, t.cache_bust_confirmed,
               t.cache_bust_wasted_tokens, t.cache_bust_cost_usd, t.req_blob_id,
               {TURN_CONTEXT_SQL}, {TURN_IDENTITY_SQL}
        FROM sessions AS s JOIN turns AS t ON t.session_id = s.id
        JOIN runs AS r ON r.id = s.run_id
        WHERE s.run_id IN ({placeholders})
        ORDER BY s.id, t.turn_index
        """,
        (DEFAULT_STAGE, *run.run_ids),
    ))


def canonical_turns(rows, pairs=None) -> list[tuple[sqlite3.Row, bool]]:
    if pairs is None:
        pairs = run_turn_pairs(rows)
    copies = set(pairs.values())
    return [
        (row, row["id"] in copies)
        for row in sorted(rows, key=lambda row: (row["session_id"], row["turn_index"]))
        if row["id"] not in pairs
    ]


def period_cutoff(period: Period) -> datetime | None:
    return (
        datetime.now(UTC) - timedelta(hours={"24h": 24, "7d": 168, "30d": 720}[period])
        if period != "all"
        else None
    )


def workflow_groups(conn):
    rows = conn.execute(
        f"{_SLICE_SQL} ORDER BY r.id, s.id, t.turn_index",
        (DEFAULT_STAGE,),
    )
    members, by_member = {}, defaultdict(list)
    for row in rows:
        key = row["member_id"]
        if key not in members:
            members[key] = dict(row, id=key)
        if row["id"] is not None:
            by_member[key].append(row)
    for run in group_workflow_runs(members.values()):
        rows = [row for key in run.run_ids for row in by_member[key]]
        yield run, members[run.id]["created_at"], rows


def read_slice(
    conn: sqlite3.Connection,
    catalog: PricingCatalog,
    source: str | None,
    model: str | None,
    period: Period,
    hide_noise: bool,
    q: str = "",
) -> tuple[list[RunSlice], dict[str, list[str]]]:
    cutoff = period_cutoff(period)
    slices = []
    sources, models = set(), set()
    for run, created_at, rows in workflow_groups(conn):
        canonical = canonical_turns(rows)
        if hide_noise and (run.run_kind == "background" or len(canonical) == 1):
            continue
        if (
            q
            and q
            not in " ".join(
                [
                    run.label,
                    str(run.id),
                    run.kandev_task_id or "",
                    run.flow or "",
                    run.version or "",
                    *run.sources,
                    *(row["model"] or "" for row, _ in canonical),
                ]
            ).casefold()
        ):
            continue
        selected = []
        for row, paired in canonical:
            date = timestamp(row["timestamp"])
            if cutoff and (date is None or date < cutoff):
                continue
            row_sources = (
                (row["source"], "codex") if paired else (row["source"],)
            )
            if model is None or row["model"] == model:
                sources.update(row_sources)
            if source is None or source in row_sources:
                if row["model"]:
                    models.add(row["model"])
                if model is None or row["model"] == model:
                    selected.append(
                        dict(
                            row,
                            date=date,
                            cost_usd=resolve_turn_cost(row, catalog),
                            cache_bust_cost_usd=resolve_bust_cost(row, catalog),
                        )
                    )
        if selected or (
            not canonical and not (source or model or cutoff or hide_noise)
        ):
            slices.append(RunSlice(run, selected, created_at, len(canonical) == 1))
    return slices, {"sources": sorted(sources), "models": sorted(models)}


def summarize_slice(entry: RunSlice) -> dict:
    run, rows = entry.run, entry.turns
    budget = Budget()
    dates = []
    for row in rows:
        budget.add(row)
        if row["date"]:
            dates.append(row["date"])
    return {
        "id": run.id,
        **asdict(run),
        **budget.payload(),
        "is_single_turn": entry.is_single_turn,
        "stages": list(dict.fromkeys(row["stage"] for row in rows)),
        "models": sorted({row["model"] for row in rows if row["model"]}),
        "sessions_count": len({row["session_id"] for row in rows}),
        "started_at": min(dates).isoformat() if dates else entry.created_at,
        "last_turn_at": max(dates).isoformat() if dates else None,
    }


def overview_budget(slices: list[RunSlice], period: Period) -> tuple[dict, list[dict]]:
    total = Budget()
    buckets: dict[datetime, Budget] = defaultdict(Budget)
    for entry in slices:
        for turn in entry.turns:
            total.add(turn)
            if date := turn["date"]:
                bucket = date.replace(
                    hour=date.hour if period == "24h" else 0,
                    minute=0,
                    second=0,
                    microsecond=0,
                )
                buckets[bucket].add(turn)
    return {
        **total.payload(),
        "runs": sum(bool(entry.turns) for entry in slices),
        "sessions_count": sum(
            len({row["session_id"] for row in entry.turns}) for entry in slices
        ),
    }, budget_timeseries(buckets, period)


def budget_timeseries(buckets: dict[datetime, Budget], period: Period) -> list[dict]:
    step = timedelta(hours=1) if period == "24h" else timedelta(days=1)
    series = []
    previous = None
    for date, budget in sorted(buckets.items()):
        if previous is not None and date - previous > step:
            gap = (date - previous) // step
            missing = range(1, gap) if period != "all" else sorted({1, gap - 1})
            for index in missing:
                empty = previous + index * step
                series.append({"timestamp": empty.isoformat(), **Budget().payload()})
        series.append({"timestamp": date.isoformat(), **budget.payload()})
        previous = date
    return series
