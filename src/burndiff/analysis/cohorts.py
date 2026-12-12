"""Compare independently filtered canonical turns in one SQLite read snapshot."""

from collections import Counter
from dataclasses import dataclass, field
from datetime import date

from burndiff.ir.configuration import snapshot

from .overview import timestamp, workflow_groups
from .pricing import CostAccumulator, load_pricing, resolve_turn_cost
from .quadratic import run_turn_pairs


@dataclass(frozen=True)
class Selection:
    start: date | None
    end: date | None
    source: str | None
    model: str | None
    project: str | None
    config: str | None

    def exclude(self, day, sources, facts) -> str | None:
        if self.start or self.end:
            if not day:
                return "missing"
            if (self.start and day < self.start) or (self.end and day > self.end):
                return "filtered"
        if self.source and self.source not in sources:
            return "filtered"
        for key in ("model", "project", "config"):
            value = getattr(self, key)
            if value and value != facts.get(key):
                return "filtered" if facts.get(key) else "missing"
        return None


@dataclass
class Sample:
    selection: Selection
    sessions: set = field(default_factory=set)
    sources: set = field(default_factory=set)
    models: set = field(default_factory=set)
    excluded: Counter = field(default_factory=Counter)
    price: CostAccumulator = field(default_factory=CostAccumulator)
    tokens: int = 0
    estimated: int = 0
    missing_config: int = 0
    missing_project: int = 0

    def add(self, row, day, sources, facts, cost):
        reason = self.selection.exclude(day, sources, facts)
        if reason or row["usage_source"] == "truncated":
            self.excluded[reason or "truncated"] += 1
            return
        self.sessions.add(row["session_id"])
        self.sources.add(row["source"])
        self.models.add(facts["model"])
        self.price.add_cost(cost)
        self.tokens += row["input_tokens"] + row["output_tokens"]
        self.estimated += row["usage_source"] == "estimated"
        self.missing_config += not facts["config"]
        self.missing_project += not facts.get("project")

    def payload(self):
        size = len(self.sessions)
        turns = self.price.turns
        return {
            "sessions": size,
            "turns": turns,
            "estimated": self.estimated,
            "missing_config": self.missing_config,
            "missing_project": self.missing_project,
            "excluded": {
                key: self.excluded[key] for key in ("filtered", "missing", "truncated")
            },
            "turns_per_session": turns / size if size else None,
            "tokens_per_session": self.tokens / size if size else None,
            "priced": turns - self.price.unpriced_turns,
            "known_usd": self.price.cost_usd if turns else None,
            "usd_per_session": self.price.cost_usd / size
            if size and not self.price.unpriced_turns
            else None,
        }


def compare_cohorts(conn, left: Selection, right: Selection) -> dict:
    catalog = load_pricing()
    baseline, candidate = Sample(left), Sample(right)
    facets = {key: Counter() for key in ("source", "model", "project", "config")}
    configs = {}
    copies = 0
    for _, _, rows in workflow_groups(conn):
        pairs = run_turn_pairs(rows)
        duplicates = {pairs[row["id"]]: row for row in rows if row["id"] in pairs}
        copies += len(pairs)
        for row in rows:
            if row["id"] in pairs:
                continue
            copy = duplicates.get(row["id"])
            facts = snapshot(row, copy)
            if facts["config"]:
                configs.setdefault(
                    facts["config"],
                    {key: value for key, value in facts.items() if key != "project"},
                )
            sources = (row["source"], "codex") if copy else (row["source"],)
            facets["source"].update(
                source
                for source in sources
                if source in {"codex", "proxy", "antigravity", "claude", "demo"}
            )
            for key in ("model", "project", "config"):
                if value := facts.get(key):
                    facets[key][value] += 1
            observed = timestamp(row["timestamp"])
            day = observed.date() if observed else None
            cost = resolve_turn_cost(row, catalog)
            for sample in (baseline, candidate):
                sample.add(row, day, sources, facts, cost)

    warnings = []
    both = (baseline, candidate)
    overlap = len(baseline.sessions & candidate.sessions)
    if overlap:
        warnings.append("overlap")
    if any(len(sample.sessions) < 5 for sample in both):
        warnings.append("small")
    if len(baseline.sources | candidate.sources) > 1:
        warnings.append("sources")
    models = baseline.models | candidate.models
    if len(models) > 1 or None in models:
        warnings.append("models")
    if any(sample.estimated for sample in both):
        warnings.append("estimated")
    if any(sample.price.unpriced_turns for sample in both):
        warnings.append("pricing")
    if any(sample.missing_config or sample.missing_project for sample in both):
        warnings.append("metadata")
    options = {
        key: sorted(value for value, _ in counts.most_common(100))
        for key, counts in facets.items()
    }
    return {
        "a": baseline.payload(),
        "b": candidate.payload(),
        "overlap": overlap,
        "copies": copies,
        "warnings": warnings,
        "facets": options,
        "configs": {key: configs[key] for key in options["config"]},
        "limited": any(len(counts) > 100 for counts in facets.values()),
    }
