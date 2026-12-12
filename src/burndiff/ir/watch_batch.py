"""Shared batch contract for a single watched transcript session."""

from math import isfinite
from typing import Annotated, Literal, TypedDict

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .configuration import validated
from .models import Block, Session, Turn, Usage

MAX_INGEST_BYTES = 8 * 1024 * 1024
_SQLITE_MAX = 2**63 - 1
type Count = Annotated[int, Field(ge=0, le=_SQLITE_MAX)]


class WatchSession(BaseModel):
    model_config = ConfigDict(strict=True)

    source_session_id: Annotated[str, Field(min_length=1)]
    is_sidechain: bool = False
    started_at: str | None = None
    meta: dict | None = None


class WatchTurn(BaseModel):
    model_config = ConfigDict(strict=True)

    turn_index: Count
    source_turn_id: str | None = None
    timestamp: str | None = None
    provider: Annotated[str, Field(min_length=1)]
    model: str | None = None
    usage: Usage
    is_compaction: bool = False
    meta: dict | None = None
    blocks: list[Block]

    @model_validator(mode="after")
    def check_counts(self):
        usage = self.usage
        if (
            not all(
                0 <= count <= _SQLITE_MAX
                for count in (
                    usage.input_tokens,
                    usage.output_tokens,
                    usage.cached_read_tokens,
                    usage.cache_write_tokens,
                )
            )
            or usage.cached_read_tokens + usage.cache_write_tokens > usage.input_tokens
        ):
            raise ValueError("Invalid token usage")
        if any(
            block.token_count is not None and not 0 <= block.token_count <= _SQLITE_MAX
            for block in self.blocks
        ):
            raise ValueError("Invalid block token count")
        return self

    @classmethod
    def from_turn(cls, turn: Turn) -> "WatchTurn":
        return cls(
            turn_index=turn.turn_index,
            source_turn_id=turn.source_turn_id,
            timestamp=turn.timestamp,
            provider=turn.provider,
            model=turn.model,
            usage=turn.usage,
            is_compaction=turn.is_compaction,
            meta=turn.meta,
            blocks=turn.blocks,
        )

    def to_turn(self, session: Session) -> Turn:
        return Turn(
            session,
            self.turn_index,
            self.provider,
            source_turn_id=self.source_turn_id,
            timestamp=self.timestamp,
            model=self.model,
            usage=self.usage,
            is_compaction=self.is_compaction,
            meta=self.meta,
            blocks=self.blocks,
        )


class WatchBatch(BaseModel):
    model_config = ConfigDict(strict=True)

    source: Literal["antigravity", "codex", "claude"]
    source_key: Annotated[str, Field(min_length=1)]
    label: Annotated[str, Field(min_length=1)]
    run_meta: dict = Field(default_factory=dict)
    session: WatchSession
    turns: Annotated[list[WatchTurn], Field(min_length=1)]

    @model_validator(mode="after")
    def check_metadata(self):
        if any(
            left.turn_index >= right.turn_index
            for left, right in zip(self.turns, self.turns[1:])
        ):
            raise ValueError("Turn indices must be strictly increasing")
        priority = self.run_meta.get("label_priority", 0)
        if type(priority) is not int or not 0 <= priority <= 3:
            raise ValueError("Invalid label priority")
        for meta in (self.run_meta, *(turn.meta or {} for turn in self.turns)):
            if "config_v1" in meta and validated(meta["config_v1"]) != meta["config_v1"]:
                raise ValueError("Invalid configuration snapshot")
            if any(
                meta.get(key) is not None and not isinstance(meta[key], str)
                for key in ("kandev_task_id", "provider_response_id", "turn_id")
            ):
                raise ValueError("Invalid metadata identity")
            tags = meta.get("tags", {})
            if not isinstance(tags, dict) or any(
                not isinstance(tags[key], str)
                for key in (
                    "flow",
                    "ver",
                    "run",
                    "stage",
                    "task_title",
                    "kandev_task_id",
                )
                if key in tags
            ):
                raise ValueError("Invalid tags")
            long_write = meta.get("cache_write_1h_tokens", 0)
            if type(long_write) is not int or not 0 <= long_write <= _SQLITE_MAX:
                raise ValueError("Invalid cache write count")
            latency = meta.get("latency_ms")
            if latency is not None and (
                type(latency) not in (int, float)
                or not 0 <= latency <= _SQLITE_MAX
                or not isfinite(latency)
            ):
                raise ValueError("Invalid latency")
        return self


class WatchAck(TypedDict):
    run_id: int
    accepted_turns: int
    max_turn_index: int
    last_turn_blocks: int
