"""Find repeated work and expensive context in the logical block lifetimes."""

import posixpath
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import groupby

from burndiff.ir.scrub import REDACTED

from .quadratic import TOOL_OUTPUTS, BlockBurn, RunBurn

LARGE_OUTPUT = 2_000


@dataclass(frozen=True)
class ToolOutputExplosion:
    block: BlockBurn
    saved_tokens: int
    saved_cost_usd: float | None
    high_share: bool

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
    reasons: dict[int, str]
    origins: dict[int, BlockBurn]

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
            high_share = block.quadratic_tokens * 100 > total * 15
            if (
                block.kind not in TOOL_OUTPUTS
                or block.replayed_event
                or not block.direct_tokens
                or not (high_share or block.direct_tokens >= LARGE_OUTPUT)
            ):
                continue
            saved_per_turn = max(0, block.direct_tokens - 500)
            removed = saved_per_turn / block.direct_tokens
            findings.append(
                ToolOutputExplosion(
                    block,
                    saved_per_turn * (block.quadratic_tokens // block.direct_tokens),
                    block.quadratic_cost_usd * removed if block.cost_known else None,
                    high_share,
                )
            )
    return findings


def file_reread(run: RunBurn) -> list[FileReread]:
    paths = defaultdict(list)
    compactions = {}
    sidechains = set()
    for session in run.sessions:
        if session.is_sidechain:
            sidechains.add(session.id)
        compactions[session.id] = [
            turn["turn_index"] for turn in session.turns if turn["is_compaction"]
        ]
        for block in session.blocks:
            if (
                block.kind == "file_read"
                and block.target_path
                and REDACTED not in block.target_path
                and not block.replayed_event
            ):
                path = posixpath.normpath(block.target_path.replace("\\", "/"))
                paths[path].append(block)

    findings = []
    for path, attempts in sorted(paths.items()):
        if len(attempts) < 2:
            continue
        by_session = set()
        reads = []
        previous = {}
        reasons = {}
        origins = {}
        for block in attempts:
            session = block.session_id
            if block.is_error:
                previous.pop(session, None)
                continue
            prior = previous.get(session)
            if reads:
                reason = "same_path"
                if prior is None:
                    if session not in by_session:
                        reason = "cross_session"
                elif bisect_right(
                    compactions[session], prior.first_seen_turn
                ) < bisect_right(compactions[session], block.first_seen_turn):
                    reason = "after_compaction"
                elif (prior.tool_name, prior.args_hash) != (
                    block.tool_name,
                    block.args_hash,
                ):
                    reason = "changed_args"
                elif (
                    prior.content_hash
                    and block.content_hash
                    and prior.content_hash != block.content_hash
                ):
                    reason = "changed_content"
                elif (
                    block.content_hash
                    and prior.content_hash == block.content_hash
                    and not prior.read_unverified
                    and not block.read_unverified
                    and prior.preview
                    and block.preview
                    and prior.direct_tokens
                    and block.direct_tokens
                    and prior.last_seen_turn >= block.last_seen_turn
                ):
                    reason = "exact_read"
                    origins[id(block)] = prior
                reasons[id(block)] = reason
            reads.append(block)
            by_session.add(session)
            if id(block) not in origins:
                previous[session] = block
        if len(reads) < 2:
            continue
        findings.append(
            FileReread(
                path,
                reads,
                "after_compaction" in reasons.values(),
                len(by_session) > 1 or bool(sidechains.intersection(by_session)),
                reasons,
                origins,
                **_impact(reads, [read for read in reads if id(read) in origins]),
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
                            **_impact(failures, []),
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
