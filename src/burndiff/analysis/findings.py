"""Finding presentation and the combined, deduplicated savings."""

from collections import Counter

from .detectors import (
    LARGE_OUTPUT,
    FindingImpact,
    file_reread,
    schema_tax,
    thrashing_loop,
    tool_output_explosion,
)
from .pricing import CostAccumulator
from .quadratic import RunBurn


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
    evidence: dict[int, list[dict]] | None = None,
    *,
    total_costs: CostAccumulator | None = None,
    saved_by_block: dict[int, int] | None = None,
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
                "large_direct": item.direct_tokens >= LARGE_OUTPUT,
                "high_share": item.high_share,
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
                "exact_count": len(item.saved_blocks),
                "reasons": dict(Counter(item.reasons.values())),
                "post_compaction": item.post_compaction,
                "cross_subagent": item.cross_subagent,
                **_impact_payload(item),
            }
            for item in rereads
        ],
        "thrashing_loop": [
            {
                "tool_name": item.tool_name,
                "count": len(item.saved_blocks),
                "duplicate_count": len(item.saved_blocks),
                "streak_length": len(item.calls),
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
    if evidence is not None:

        def record(block, kind, reason, saved_tokens=0, **details):
            evidence.setdefault(id(block), []).append(
                dict(
                    kind=kind,
                    reason=reason,
                    tokens=block.quadratic_tokens,
                    direct_tokens=block.direct_tokens,
                    saved_tokens=saved_tokens,
                    **details,
                )
            )

        for item in explosions:
            record(
                item.block,
                "output",
                "large_direct" if item.direct_tokens >= LARGE_OUTPUT else "high_share",
                item.saved_tokens,
                high_share=item.high_share,
                session_percent=item.session_percent,
            )
        targets = {}
        if any(item.origins for item in rereads):
            for session in burn.sessions:
                ids = {turn["turn_index"]: turn["id"] for turn in session.turns}
                positions = Counter()
                for block in session.blocks:
                    index = block.first_seen_turn
                    targets[id(block)] = f"op:{ids[index]}:{positions[index]}"
                    positions[index] += 1
        for item in rereads:
            for block in item.reads[1:]:
                origin = item.origins.get(id(block))
                record(
                    block,
                    "read",
                    item.reasons[id(block)],
                    block.quadratic_tokens if origin else 0,
                    repeat_of=targets.get(id(origin)),
                )
        for item in loops:
            details = {
                "duplicate_count": len(item.saved_blocks),
                "streak_length": len(item.calls),
            }
            for block in item.saved_blocks:
                record(
                    block, "loop", "duplicate_args", block.quadratic_tokens, **details
                )
            if not item.repeated_args:
                record(item.calls[-1], "loop", "consecutive_errors", **details)
        for item in schemas:
            for block in item.saved_blocks:
                record(block, "schema", "unused_schema", block.quadratic_tokens)
    if saved_by_block is not None:
        saved_by_block.update(savings)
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
