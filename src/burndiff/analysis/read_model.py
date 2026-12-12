"""Materialized dashboard projections within the canonical SQLite database."""

import hashlib
import json
import sqlite3
import zlib
from bisect import bisect_left, bisect_right
from collections import defaultdict
from contextlib import closing
from dataclasses import asdict, dataclass, field
from functools import cache, lru_cache
from itertools import accumulate
from pathlib import Path
from threading import Lock

from burndiff.ir.db import connect
from burndiff.ir.models import Usage
from burndiff.ir.repo import Repository
from burndiff.ir.tokens import count_tokens

from .findings import _findings, _savings_payload
from .overview import (
    Budget,
    Period,
    budget_timeseries,
    bust_budget_tokens,
    canonical_turns,
    period_cutoff,
    timestamp,
    workflow_turns,
)
from .pricing import (
    _LONG_CONTEXT,
    CostAccumulator,
    PricingCatalog,
    _cost,
    _wasted,
    resolve_bust_cost,
    resolve_turn_cost,
)
from .problems import overview_problems, problem_order
from .quadratic import (
    WORKFLOW_RUNS_SQL,
    WorkflowRun,
    analyze_run,
    attribution_denominators,
    attribution_rate,
    group_workflow_runs,
    run_turn_pairs,
)

_THRESHOLDS = tuple(sorted({threshold for threshold, _ in _LONG_CONTEXT.values()}))
_TURN_COST_KEYS = (
    "model",
    "input_tokens",
    "output_tokens",
    "cached_read_tokens",
    "cache_write_tokens",
    "usage_source",
    "cost_usd",
    "cache_write_1h",
)
_SYNC_LOCK = Lock()


def _json(value) -> str:
    return json.dumps(value, separators=(",", ":"), ensure_ascii=False)


def _pricing_key(catalog: PricingCatalog) -> str:
    encoded = _json(
        [
            sorted((model, asdict(price)) for model, price in catalog.models.items()),
            sorted(catalog.aliases.items()),
        ]
    )
    return hashlib.sha256(encoded.encode()).hexdigest()


def backfill_block_tokens(conn: sqlite3.Connection) -> int:
    """Fill historical counts in bounded batches, outside the writer lock."""
    repo = Repository(conn)

    @lru_cache(maxsize=4096)
    def measured(blob_id):
        text = repo.read_blob(blob_id).decode() if blob_id else ""
        return count_tokens(text) if text else 0

    count = last_id = 0
    while rows := conn.execute(
        """
        SELECT id, blob_id FROM blocks
        WHERE id > ? AND token_count IS NULL ORDER BY id LIMIT 512
        """,
        (last_id,),
    ).fetchall():
        last_id = rows[-1]["id"]
        updates = [
            (measured(row["blob_id"]), row["id"], row["blob_id"]) for row in rows
        ]
        with conn:
            count += conn.executemany(
                """
                UPDATE blocks SET token_count = ?, token_count_estimated = 1
                WHERE id = ? AND blob_id IS ? AND token_count IS NULL
                """,
                updates,
            ).rowcount
    return count


@dataclass
class Charges:
    turns: int = 0
    input: int = 0
    cached: int = 0
    write: int = 0
    write_1h: int = 0
    output: int = 0
    cost: float = 0.0
    busts: int = 0
    lost: int = 0
    bust_budget: int = 0
    bust_cost: float = 0.0

    def add(self, row) -> None:
        self.turns += 1
        self.input += row["input_tokens"]
        self.cached += row["cached_read_tokens"]
        self.write += row["cache_write_tokens"]
        self.write_1h += min(max(0, row["cache_write_1h"]), row["cache_write_tokens"])
        self.output += row["output_tokens"]
        self.cost += row["cost_usd"] or 0
        if row["cache_bust_confirmed"]:
            self.busts += 1
            self.lost += row["cache_bust_wasted_tokens"] or 0
            self.bust_budget += bust_budget_tokens(row)
            self.bust_cost += row["cache_bust_cost_usd"] or 0


@dataclass
class Hour:
    source: str
    paired: bool
    model: str | None
    first_at: str = ""
    last_at: str = ""
    sessions: set[int] = field(default_factory=set)
    stages: dict[str, tuple[int, int]] = field(default_factory=dict)
    charges: dict[tuple, Charges] = field(default_factory=dict)
    priced: Budget | None = None

    def add(self, row, date: str) -> None:
        self.first_at = min(self.first_at or date, date)
        self.last_at = max(self.last_at, date)
        self.sessions.add(row["session_id"])
        order = (row["session_id"], row["turn_index"])
        self.stages[row["stage"]] = min(order, self.stages.get(row["stage"], order))
        key = (
            bisect_left(_THRESHOLDS, row["input_tokens"]),
            row["usage_source"],
            row["cost_usd"] is not None,
            row["cache_bust_cost_usd"] is not None,
            row["cache_bust_wasted_tokens"] is not None,
        )
        self.charges.setdefault(key, Charges()).add(row)

    @property
    def sources(self) -> tuple[str, ...]:
        return (self.source, "codex") if self.paired else (self.source,)

    def encode(self, resolve) -> list:
        return [
            self.source,
            self.paired,
            self.model,
            self.first_at,
            self.last_at,
            sorted(self.sessions),
            list(self.stages.items()),
            [[key, list(vars(value).values())] for key, value in self.charges.items()],
            self.budget(resolve).encode(),
        ]

    @classmethod
    def decode(cls, value: list, reprice: bool) -> "Hour":
        source, paired, model, first, last, sessions, stages, charges, priced = value
        return cls(
            source,
            paired,
            model,
            first,
            last,
            set(sessions),
            dict(stages),
            {tuple(key): Charges(*amounts) for key, amounts in charges}
            if reprice
            else {},
            None if reprice else Budget.decode(priced),
        )

    def budget(self, resolve) -> Budget:
        if self.priced is not None:
            return self.priced
        result = Budget()
        for (
            tier,
            usage_source,
            stored,
            stored_bust,
            has_loss,
        ), values in self.charges.items():
            price, overridden = resolve(self.model, tier)
            usage = Usage(
                values.input, values.output, values.cached, values.write, usage_source
            )
            cost = (
                values.cost
                if stored and not overridden and usage_source != "truncated"
                else _cost(price, usage, values.write_1h)
            )
            bust_cost = None
            if usage_source != "truncated":
                if stored_bust and not overridden:
                    bust_cost = values.bust_cost
                elif has_loss:
                    bust_cost = _wasted(price, values.lost)
            part = Budget()
            metrics = part.metrics
            metrics.add_cost(cost, turns=values.turns)
            metrics.input_tokens = values.input
            metrics.output_tokens = values.output
            metrics.cached_tokens = values.cached
            metrics.cache_write_tokens = values.write
            metrics.cache_busts_count = values.busts
            metrics.cache_bust_wasted_tokens = values.lost
            metrics.cache_bust_cost_usd = bust_cost if values.busts else 0.0
            part.bust_budget_tokens = values.bust_budget
            result.merge(part)
        return result


@dataclass
class Projection:
    run: WorkflowRun
    created_at: str
    count: int
    models: list[str]
    search: str
    pricing_key: str = ""
    full_costs: tuple[float | None, float | None] = (0.0, 0.0)
    waste_tokens: int = 0
    waste_cost: dict = field(default_factory=dict)
    issues: list = field(default_factory=list)
    evidence_version: int = 0
    waste_basis: bytes = b""
    hours: dict[str, list[Hour]] = field(default_factory=dict)
    overlay: bool = False

    def summary(self) -> str:
        return _json(
            [
                asdict(self.run),
                self.created_at,
                self.count,
                self.models,
                self.search,
                self.pricing_key,
                self.full_costs,
                self.waste_tokens,
                self.waste_cost,
                self.issues,
                self.evidence_version,
            ]
        )

    @classmethod
    def decode(cls, row) -> "Projection":
        run, *summary = json.loads(row["summary"])
        run["run_ids"] = tuple(run["run_ids"])
        run["sources"] = tuple(run["sources"])
        return cls(WorkflowRun(**run), *summary, waste_basis=row["waste_basis"])


def _hours(turns: list[tuple]) -> dict[str, list[Hour]]:
    groups = defaultdict(dict)
    for row, paired in turns:
        date = timestamp(row["timestamp"])
        hour = (
            date.replace(minute=0, second=0, microsecond=0).isoformat() if date else ""
        )
        key = row["source"], paired, row["model"]
        group = groups[hour].setdefault(key, Hour(*key))
        group.add(row, date.isoformat() if date else "")
    return {hour: list(values.values()) for hour, values in groups.items()}


def _price_resolver(catalog):
    @cache
    def resolve(name, tier):
        representative = _THRESHOLDS[tier - 1] + 1 if tier else 0
        return catalog.resolve(name, representative)

    return resolve


def _waste_projection(
    conn, run, catalog, canonical, *, use_cache, turn_ids=None, issues=None, pairs=None
):
    if not canonical:
        return 0, CostAccumulator(), b""
    current = CostAccumulator()
    saved = {}
    burn = analyze_run(conn, run, catalog, use_cache=use_cache, turn_ids=turn_ids)
    evidence = {} if issues is not None else None
    _, _, waste = _findings(burn, evidence, total_costs=current, saved_by_block=saved)
    if issues is not None:
        sources = {row["id"]: (row, paired) for row, paired in canonical}
        for item in overview_problems(conn, burn, evidence, pairs):
            row, paired = sources[item["turn_id"]]
            issues.append((row["source"], paired, row["model"], row["timestamp"], item))
    raw = {row["id"]: row for row, _ in canonical}
    basis = []
    for session in burn.sessions:
        indices = [turn["turn_index"] for turn in session.turns]
        intervals = [
            [
                bisect_left(indices, block.first_seen_turn),
                bisect_right(indices, block.last_seen_turn),
                block.direct_tokens,
                tokens / block.quadratic_tokens,
            ]
            for block in session.blocks
            if (tokens := saved.get(id(block), 0))
        ]
        if intervals:
            turns = [
                [*(raw[turn["id"]][key] for key in _TURN_COST_KEYS), denominator]
                for turn, denominator in zip(
                    session.turns,
                    attribution_denominators(session.turns, session.blocks),
                    strict=True,
                )
            ]
            basis.append([turns, intervals])
    return (
        waste["tokens"],
        current,
        zlib.compress(_json(basis).encode()) if basis else b"",
    )


def _reprice_waste(basis: bytes, catalog: PricingCatalog) -> CostAccumulator:
    costs = CostAccumulator()
    for turns, intervals in json.loads(zlib.decompress(basis)) if basis else ():
        rates, known = [], []
        for *values, denominator in turns:
            turn = dict(zip(_TURN_COST_KEYS, values, strict=True))
            cost = resolve_turn_cost(turn, catalog)
            rates.append(attribution_rate(turn, cost, denominator, catalog))
            known.append(cost is not None)
        cumulative = list(accumulate(rates, initial=0.0))
        cost = sum(
            direct * (cumulative[stop] - cumulative[start]) * ratio
            for start, stop, direct, ratio in intervals
        )
        end = priced = unpriced = 0
        interval_index = 0
        for i, is_known in enumerate(known):
            while interval_index < len(intervals) and intervals[interval_index][0] <= i:
                end = max(end, intervals[interval_index][1])
                interval_index += 1
            if i < end:
                priced += is_known
                unpriced += not is_known
        costs.add_cost(cost, turns=priced)
        costs.add_cost(None, turns=unpriced)
    return costs


def _project(conn, run, created_at, catalog, key, *, waste, use_cache):
    rows = workflow_turns(conn, run)
    pairs = run_turn_pairs(rows)
    canonical = canonical_turns(rows, pairs)
    models = sorted({row["model"] for row, _ in canonical if row["model"]})
    search = " ".join(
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
    projection = Projection(
        run, created_at, len(canonical), models, search, key, evidence_version=1
    )
    projection.hours = _hours(canonical)
    budget = Budget()
    for row, _ in canonical:
        budget.add(
            dict(
                row,
                cost_usd=resolve_turn_cost(row, catalog),
                cache_bust_cost_usd=resolve_bust_cost(row, catalog),
            )
        )
    projection.full_costs = (
        budget.metrics.cost_usd,
        budget.metrics.cache_bust_cost_usd,
    )
    if waste:
        tokens, costs, basis = _waste_projection(
            conn,
            run,
            catalog,
            canonical,
            use_cache=use_cache,
            issues=projection.issues,
            pairs=pairs,
        )
        projection.waste_tokens, projection.waste_cost, projection.waste_basis = (
            tokens,
            asdict(costs),
            basis,
        )
    return projection


def _pending(conn):
    return conn.execute(
        """
        SELECT dirty_seq, generation, EXISTS (SELECT 1 FROM dirty_runs) AS pending
        FROM read_model_meta WHERE id = 1
        """
    ).fetchone()


def _changed(conn, catalog, *, legacy=False, waste=True, use_cache=True):
    """Expand dirty source runs to their previous and current workflow groups."""
    if legacy:
        previous, dirty = set(), None
    else:
        previous = {
            row[0]
            for row in conn.execute(
                """
                SELECT DISTINCT m.workflow_key FROM workflow_run_members AS m
                JOIN dirty_runs AS d ON d.run_id = m.run_id
                """
            )
        }
        dirty = {
            row[0]
            for row in conn.execute(
                """
                SELECT run_id FROM dirty_runs UNION
                SELECT old.run_id FROM dirty_runs AS d
                JOIN workflow_run_members AS m ON m.run_id = d.run_id
                JOIN workflow_run_members AS old ON old.workflow_key = m.workflow_key
                """
            )
        }
    if dirty == set():
        return previous, []
    rows = conn.execute(f"{WORKFLOW_RUNS_SQL} ORDER BY r.id").fetchall()
    created = {row["id"]: row["created_at"] for row in rows}
    groups = [
        run
        for run in group_workflow_runs(rows)
        if dirty is None or dirty.intersection(run.run_ids)
    ]
    members = {member for run in groups for member in run.run_ids}
    if members and not legacy:
        placeholders = ", ".join("?" for _ in members)
        previous.update(
            row[0]
            for row in conn.execute(
                f"""
                SELECT DISTINCT workflow_key FROM workflow_run_members
                WHERE run_id IN ({placeholders})
                """,
                tuple(members),
            )
        )
    key = _pricing_key(catalog)
    return previous, [
        _project(
            conn,
            run,
            created[run.id],
            catalog,
            key,
            waste=waste,
            use_cache=use_cache and len(groups) <= 3,
        )
        for run in groups
    ]


def _publish(conn, previous, projections, state, catalog) -> bool:
    # Serialize payloads before taking the writer lock.
    summaries = [
        (entry.run.id, entry.summary(), entry.waste_basis) for entry in projections
    ]
    resolve = _price_resolver(catalog)
    hours = [
        (entry.run.id, key, _json([hour.encode(resolve) for hour in values]))
        for entry in projections
        for key, values in entry.hours.items()
    ]
    members = [
        (member, entry.run.id) for entry in projections for member in entry.run.run_ids
    ]
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        if _pending(conn)["generation"] != state["generation"]:
            return False
        conn.executemany(
            "DELETE FROM workflow_summaries WHERE workflow_key = ?",
            ((key,) for key in previous | {entry.run.id for entry in projections}),
        )
        conn.executemany("INSERT INTO workflow_summaries VALUES (?, ?, ?)", summaries)
        conn.executemany("INSERT INTO workflow_rollups VALUES (?, ?, ?)", hours)
        conn.executemany("INSERT INTO workflow_run_members VALUES (?, ?)", members)
        conn.execute(
            "DELETE FROM dirty_runs WHERE dirty_seq <= ?", (state["dirty_seq"],)
        )
        conn.execute(
            "UPDATE read_model_meta SET generation = generation + 1 WHERE id = 1"
        )
    return True


def sync_read_model(
    conn: sqlite3.Connection, catalog: PricingCatalog, *, use_cache=True, upgrade=False
) -> int:
    with _SYNC_LOCK:
        if upgrade:
            with conn:
                conn.execute("""
                    INSERT OR IGNORE INTO dirty_runs (run_id, dirty_seq)
                    SELECT workflow_key, dirty_seq FROM workflow_summaries, read_model_meta
                    WHERE json_extract(summary, '$[10]') IS NULL
                """)
        while True:
            with conn:
                conn.execute("BEGIN")
                state = _pending(conn)
                if not state["pending"]:
                    return 0
                previous, projections = _changed(conn, catalog, use_cache=use_cache)
            if _publish(conn, previous, projections, state, catalog):
                return len(projections)


def refresh_read_model(db: Path, catalog: PricingCatalog) -> None:
    try:
        # Keep the common case read-only, including across web workers.
        with closing(connect(db, read_only=True)) as reader:
            if not _pending(reader)["pending"]:
                return
        with closing(connect(db, must_exist=True)) as writer:
            sync_read_model(writer, catalog)
    except sqlite3.OperationalError as exc:
        if _read_only_model(exc):
            return
        raise


def _read_only_model(exc: sqlite3.OperationalError) -> bool:
    return (
        exc.sqlite_errorcode & 255 == sqlite3.SQLITE_READONLY
        or "no such table: read_model_meta" in str(exc)
    )


def _read_projections(
    conn, catalog, *, hours: bool, waste: bool, cutoff_hour: str, refresh=None
):
    try:
        state = _pending(conn)
    except sqlite3.OperationalError as exc:
        if _read_only_model(exc):
            return _changed(conn, catalog, legacy=True, waste=waste)[1]
        raise

    if state["pending"] and refresh is not None:
        refresh()
    previous, changed = (
        _changed(conn, catalog, waste=waste) if state["pending"] else (set(), [])
    )
    projection = {entry.run.id: entry for entry in changed}
    for entry in changed:
        entry.overlay = True
    stale = previous | projection.keys()
    for row in conn.execute(
        """
        SELECT workflow_key, summary, CASE WHEN ? THEN waste_basis ELSE X'' END AS waste_basis
        FROM workflow_summaries
        """,
        (waste,),
    ):
        if row["workflow_key"] not in stale:
            projection[row["workflow_key"]] = Projection.decode(row)
    if hours:
        pricing_key = _pricing_key(catalog)
        for key, hour, payload in conn.execute(
            "SELECT workflow_key, hour_utc, payload FROM workflow_rollups WHERE hour_utc >= ?",
            (cutoff_hour,),
        ):
            if key not in stale:
                entry = projection[key]
                reprice = entry.pricing_key != pricing_key
                entry.hours[hour] = [
                    Hour.decode(row, reprice) for row in json.loads(payload)
                ]
    return sorted(projection.values(), key=lambda entry: entry.run.id)


def query_meta(conn, catalog):
    try:
        has_runs, pending, sources, models = conn.execute(
            """
            WITH facets AS MATERIALIZED (
                SELECT json_extract(summary, '$[0].sources') AS sources,
                       json_extract(summary, '$[3]') AS models
                FROM workflow_summaries
            )
            SELECT EXISTS (SELECT 1 FROM facets), EXISTS (SELECT 1 FROM dirty_runs),
                   (SELECT json_group_array(DISTINCT j.value) FROM facets, json_each(sources) AS j),
                   (SELECT json_group_array(DISTINCT j.value) FROM facets, json_each(models) AS j)
            """
        ).fetchone()
    except sqlite3.OperationalError as exc:
        if "no such table: workflow_summaries" not in str(exc):
            raise
    else:
        if not pending:
            return {
                "has_runs": bool(has_runs),
                "sources": sorted(json.loads(sources)),
                "models": sorted(json.loads(models)),
            }
    projections = _read_projections(
        conn, catalog, hours=False, waste=False, cutoff_hour=""
    )
    return {
        "has_runs": bool(projections),
        "sources": sorted(
            {source for entry in projections for source in entry.run.sources}
        ),
        "models": sorted({model for entry in projections for model in entry.models}),
    }


def _hour_key(date):
    return date.replace(minute=0, second=0, microsecond=0).isoformat()


def _selected_hours(entry, cutoff, hour_key, raw_turns):
    for hour, parts in entry.hours.items():
        if hour < hour_key:
            continue
        if cutoff and hour == hour_key:
            parts = [part for part in parts if part.last_at >= cutoff]
            if any(part.first_at < cutoff for part in parts):
                boundary = [
                    (row, paired)
                    for row, paired in raw_turns()
                    if (date := timestamp(row["timestamp"])) is not None
                    and _hour_key(date) == hour
                    and date.isoformat() >= cutoff
                ]
                parts = _hours(boundary).get(hour, ())
        yield hour, parts


def _query(
    conn,
    catalog,
    source,
    model,
    period,
    hide_noise,
    q="",
    *,
    waste,
    filtered=None,
    missing=None,
    refresh=None,
):
    cutoff = period_cutoff(period)
    cutoff_key = cutoff.isoformat() if cutoff else ""
    first_hour = _hour_key(cutoff) if cutoff else ""
    projections = _read_projections(
        conn, catalog, hours=True, waste=waste, cutoff_hour=first_hour, refresh=refresh
    )
    pricing_key = _pricing_key(catalog)
    sources, models = set(), set()
    total = Budget()
    series = defaultdict(Budget)
    savings = CostAccumulator()
    saved_tokens = sessions_count = 0
    summaries = []

    resolve = _price_resolver(catalog)

    highlights = []
    groups = {}
    legacy_estimates = False
    for entry in projections:
        run = entry.run
        if (hide_noise and (run.run_kind == "background" or entry.count == 1)) or (
            q and q not in entry.search
        ):
            continue

        @lru_cache(maxsize=1)
        def raw_turns(run=run):
            return canonical_turns(workflow_turns(conn, run))

        budget = Budget()
        sessions, stages = set(), {}
        started, last = None, None
        run_models = set()
        for hour, parts in _selected_hours(entry, cutoff_key, first_hour, raw_turns):
            for part in parts:
                source_matches = source is None or source in part.sources
                model_matches = model is None or model == part.model
                if model_matches:
                    sources.update(part.sources)
                if source_matches and part.model:
                    models.add(part.model)
                if not (source_matches and model_matches):
                    continue
                hours_budget = part.budget(resolve)
                budget.merge(hours_budget)
                if waste and hour:
                    date = timestamp(hour)
                    if period != "24h":
                        date = date.replace(hour=0)
                    series[date].merge(hours_budget)
                sessions.update(part.sessions)
                for stage, order in part.stages.items():
                    order = tuple(order)
                    stages[stage] = min(order, stages.get(stage, order))
                if part.model:
                    run_models.add(part.model)
                if part.first_at:
                    started = min(started or part.first_at, part.first_at)
                    last = max(last or part.last_at, part.last_at)

        selected = budget.metrics.turns
        if not selected and (
            entry.count or source or model or cutoff or hide_noise or waste
        ):
            continue
        if selected == entry.count and entry.pricing_key == pricing_key:
            budget.metrics.cost_usd, budget.metrics.cache_bust_cost_usd = (
                entry.full_costs
            )
        summary = {
            "id": run.id,
            **asdict(run),
            **budget.payload(),
            "is_single_turn": entry.count == 1,
            "stages": sorted(stages, key=stages.__getitem__),
            "models": sorted(run_models),
            "sessions_count": len(sessions),
            "started_at": started or entry.created_at,
            "last_turn_at": last,
        }
        if waste:
            legacy_estimates |= not entry.evidence_version
            seen = set()
            counted = set()
            for origin, paired, name, instant, item in entry.issues:
                if source and source != origin and not (paired and source == "codex"):
                    continue
                if model and model != name:
                    continue
                if cutoff and ((date := timestamp(instant)) is None or date < cutoff):
                    continue
                key = (item["kind"], item.get("tool"), item.get("code"), item.get("reason"))
                if key not in groups:
                    groups[key] = {"events": 0, "runs": 0, "examples": []}
                group = groups[key]
                group["events"] += 1
                if key not in counted:
                    counted.add(key)
                    group["runs"] += 1
                    if len(group["examples"]) < 3:
                        group["examples"].append(item)
                if item["kind"] not in seen:
                    highlights.append(item)
                    seen.add(item["kind"])
            total.merge(budget)
            sessions_count += len(sessions)
            if selected == entry.count:
                tokens = entry.waste_tokens
                costs = (
                    CostAccumulator(**entry.waste_cost)
                    if entry.pricing_key == pricing_key
                    else _reprice_waste(entry.waste_basis, catalog)
                )
            elif (
                filtered
                and not entry.overlay
                and (cached := filtered.get(run.id)) is not None
                and cached["selected_count"] == selected
            ):
                tokens = cached["waste_tokens"]
                costs = (
                    CostAccumulator(**json.loads(cached["costs"]))
                    if cached["pricing_key"] == pricing_key
                    else _reprice_waste(cached["basis"], catalog)
                )
            else:
                canonical = raw_turns()
                ids = {
                    row["id"]
                    for row, paired in canonical
                    if (
                        source is None
                        or source == row["source"]
                        or (paired and source == "codex")
                    )
                    and (model is None or row["model"] == model)
                    and (
                        not cutoff
                        or (date := timestamp(row["timestamp"])) is not None
                        and date >= cutoff
                    )
                }
                tokens, costs, basis = _waste_projection(
                    conn, run, catalog, canonical, use_cache=False, turn_ids=ids
                )
                if missing is not None and not entry.overlay:
                    missing.append(
                        (
                            run.id,
                            selected,
                            tokens,
                            pricing_key,
                            _json(asdict(costs)),
                            basis,
                        )
                    )
            summary["waste_tokens"] = tokens
            saved_tokens += tokens
            savings.add_cost(costs.cost_usd, turns=costs.turns - costs.unpriced_turns)
            savings.add_cost(None, turns=costs.unpriced_turns)
        summaries.append(summary)
    return summaries, {
        "legacy_estimates": legacy_estimates,
        "problem_groups": sorted(
            groups.values(), key=lambda group: (-group["runs"], -group["events"])
        ),
        "problems": sorted(highlights, key=problem_order)[:10],
        "totals": {
            **total.payload(),
            "runs": len(summaries),
            "sessions_count": sessions_count,
        },
        "timeseries": budget_timeseries(series, period),
        "facets": {"sources": sorted(sources), "models": sorted(models)},
        "waste_summary": _savings_payload(saved_tokens, savings),
    }


def query_runs(
    conn, catalog, source, model, period: Period, hide_noise, q, *, refresh=None
):
    return _query(
        conn,
        catalog,
        source,
        model,
        period,
        hide_noise,
        q,
        waste=False,
        refresh=refresh,
    )[0]


def _publish_filtered(db: Path, selector: str, state, missing: list) -> None:
    try:
        with closing(connect(db, must_exist=True)) as writer, writer:
            writer.execute("BEGIN IMMEDIATE")
            current = _pending(writer)
            if (
                current["generation"] != state["generation"]
                or current["dirty_seq"] != state["dirty_seq"]
            ):
                return
            writer.executemany(
                """
                INSERT INTO workflow_filtered_waste VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT (selector, workflow_key) DO UPDATE SET
                    selected_count = excluded.selected_count,
                    waste_tokens = excluded.waste_tokens,
                    pricing_key = excluded.pricing_key,
                    costs = excluded.costs,
                    basis = excluded.basis
                """,
                ((selector, *entry) for entry in missing),
            )
    except sqlite3.OperationalError as exc:
        if not _read_only_model(exc):
            raise


def query_overview(
    conn, catalog, source, model, period: Period, hide_noise, *, db=None
):
    selector = _json(["evidence-v1", period, source, model])
    state, filtered, missing = None, {}, []
    if source is not None or model is not None or period != "all":
        try:
            state = _pending(conn)
        except sqlite3.OperationalError as exc:
            if not _read_only_model(exc):
                raise
        else:
            # For fixed source/model filters, a time window selects a suffix.
            # Its length identifies the same turns until an eligible turn expires.
            filtered = {
                row["workflow_key"]: row
                for row in conn.execute(
                    "SELECT * FROM workflow_filtered_waste WHERE selector = ?",
                    (selector,),
                )
            }
    summaries, overview = _query(
        conn,
        catalog,
        source,
        model,
        period,
        hide_noise,
        waste=True,
        filtered=filtered,
        missing=missing if db is not None and state is not None else None,
    )
    if missing:
        _publish_filtered(db, selector, state, missing)
    return {
        **overview,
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
    }
