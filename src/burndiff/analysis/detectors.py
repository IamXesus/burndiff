"""Find repeated work and expensive context in the logical block lifetimes."""

import posixpath
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import groupby

from .quadratic import TOOL_OUTPUTS, BlockBurn, RunBurn


@dataclass(frozen=True)
class ToolOutputExplosion:
    block: BlockBurn
    saved_tokens: int
    saved_cost_usd: float | None

    @property
    def direct_tokens(self) -> int:
        return self.block.direct_tokens

    @property
    def turns(self) -> int:
        return self.block.quadratic_tokens // self.block.direct_tokens

    @property
    def first_seen_turn(self) -> int:
        return self.block.first_seen_turn

    @property
    def last_seen_turn(self) -> int:
        return self.block.last_seen_turn

    @property
    def session_percent(self) -> float:
        return self.block.session_percent

    @property
    def run_percent(self) -> float:
        return self.block.run_percent


@dataclass(frozen=True, kw_only=True)
class FindingImpact:
    stage: str
    stages: list[str]
    turns: int
    preview: str
    category: str
    saved_tokens: int
    saved_cost_usd: float | None
    saved_blocks: list[BlockBurn]


@dataclass(frozen=True)
class FileReread(FindingImpact):
    target_path: str
    reads: list[BlockBurn]
    post_compaction: bool
    cross_subagent: bool

    @property
    def count(self) -> int:
        return len(self.reads)


@dataclass(frozen=True)
class ThrashingLoop(FindingImpact):
    tool_name: str
    calls: list[BlockBurn]
    repeated_args: bool


@dataclass(frozen=True)
class SchemaTax(FindingImpact):
    session_id: int
    input_percent: float
    unused_tools: tuple[str, ...]
    schemas: list[BlockBurn]


def _impact(blocks: list[BlockBurn], saved: list[BlockBurn]) -> dict:
    first = blocks[0]
    return {
        "stage": first.stage,
        "stages": list(dict.fromkeys(block.stage for block in blocks)),
        "turns": sum(block.turns_alive for block in blocks),
        "preview": first.preview,
        "category": first.category,
        "saved_tokens": sum(block.quadratic_tokens for block in saved),
        "saved_cost_usd": (
            sum(block.quadratic_cost_usd for block in saved)
            if all(block.cost_known for block in saved)
            else None
        ),
        "saved_blocks": saved,
    }


def tool_output_explosion(run: RunBurn) -> list[ToolOutputExplosion]:
    findings = []
    for session in run.sessions:
        total = session.quadratic_tokens
        for block in session.blocks:
            if (
                block.kind not in TOOL_OUTPUTS
                or block.quadratic_tokens * 100 <= total * 15
            ):
                continue
            saved_per_turn = max(0, block.direct_tokens - 500)
            removed = saved_per_turn / block.direct_tokens
            findings.append(
                ToolOutputExplosion(
                    block,
                    saved_per_turn * (block.quadratic_tokens // block.direct_tokens),
                    block.quadratic_cost_usd * removed if block.cost_known else None,
                )
            )
    return findings


def file_reread(run: RunBurn) -> list[FileReread]:
    paths = defaultdict(list)
    compactions = {}
    sidechains = set()
    turn_order = {}
    for session in run.sessions:
        if session.is_sidechain:
            sidechains.add(session.id)
        compactions[session.id] = [
            turn["turn_index"] for turn in session.turns if turn["is_compaction"]
        ]
        turn_order.update(
            ((session.id, turn["turn_index"]), turn.get("id", 0))
            for turn in session.turns
        )
        for block in session.blocks:
            if (
                block.kind == "file_read"
                and block.target_path
                and not block.replayed_event
                and not block.is_error
            ):
                path = posixpath.normpath(block.target_path.replace("\\", "/"))
                paths[path].append(block)

    findings = []
    for path, reads in sorted(paths.items()):
        if len(reads) < 2:
            continue
        by_session = defaultdict(list)
        for block in reads:
            by_session[block.session_id].append(block.first_seen_turn)
        compacted = any(
            indices[0] < at <= indices[-1]
            for session, indices in by_session.items()
            for at in compactions[session]
        )
        reads.sort(
            key=lambda block: turn_order.get(
                (block.session_id, block.first_seen_turn), 0
            )
        )
        findings.append(
            FileReread(
                path,
                reads,
                compacted,
                len(by_session) > 1 or bool(sidechains.intersection(by_session)),
                **_impact(reads, reads[1:]),
            )
        )
    return findings


def thrashing_loop(run: RunBurn) -> list[ThrashingLoop]:
    findings = []
    for session in run.sessions:
        calls = (
            block
            for block in session.blocks
            if block.kind == "tool_call" and not block.replayed_event
        )
        for name, group in groupby(calls, key=lambda block: block.tool_name):
            streak = list(group)
            if not name or len(streak) < 3:
                continue
            args = Counter(
                block.args_hash for block in streak if block.args_hash is not None
            )
            if any(count >= 2 for count in args.values()):
                seen = set()
                duplicates = []
                for block in streak:
                    if block.args_hash in seen:
                        duplicates.append(block)
                    if block.args_hash is not None:
                        seen.add(block.args_hash)
                findings.append(
                    ThrashingLoop(
                        name, streak, repeated_args=True, **_impact(streak, duplicates)
                    )
                )
                continue
            for error, subgroup in groupby(streak, key=lambda block: block.is_error):
                failures = list(subgroup)
                if error and len(failures) >= 3:
                    findings.append(
                        ThrashingLoop(
                            name,
                            failures,
                            repeated_args=False,
                            **_impact(failures, failures[1:]),
                        )
                    )
    return findings


def schema_tax(run: RunBurn) -> list[SchemaTax]:
    findings = []
    for session in run.sessions:
        schemas = [block for block in session.blocks if block.kind == "tool_schema"]
        if not schemas:
            continue
        declared = {schema.tool_name for schema in schemas if schema.tool_name}
        called = {
            block.tool_name for block in session.blocks if block.kind == "tool_call"
        }
        if any(block.from_exec for block in session.blocks):
            called.add("exec")
        unused = tuple(sorted(declared - called))
        input_tokens = sum(turn["input_tokens"] for turn in session.turns)
        schema_tokens = sum(block.quadratic_tokens for block in schemas)
        percent = 100 * schema_tokens / input_tokens if input_tokens else 0
        if schema_tokens >= 2000 or (
            input_tokens and schema_tokens * 50 >= input_tokens
        ):
            saved = [block for block in schemas if block.tool_name in unused]
            findings.append(
                SchemaTax(
                    session.id, percent, unused, schemas, **_impact(schemas, saved)
                )
            )
    return findings
