from dataclasses import dataclass, field
from typing import Literal

type UsageSource = Literal["provider", "estimated", "truncated"]


@dataclass(frozen=True)
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cached_read_tokens: int = 0
    cache_write_tokens: int = 0
    source: UsageSource = "provider"


@dataclass(frozen=True)
class Session:
    source_session_id: str = "default"
    is_sidechain: bool = False
    started_at: str | None = None


@dataclass
class Block:
    kind: str
    content: object
    role: str | None = None
    target_path: str | None = None
    tool_name: str | None = None
    args: object = None
    is_error: bool = False
    token_count: int | None = None


@dataclass
class Turn:
    session: Session
    turn_index: int
    provider: str
    source_turn_id: str | None = None
    timestamp: str | None = None
    model: str | None = None
    usage: Usage | None = None
    is_compaction: bool = False
    blocks: list[Block] = field(default_factory=list)
    req_blob_id: int | None = None
    meta: dict | None = None
    cost_usd: float | None = None
    cache_bust_confirmed: bool = False
    cache_bust_reason: str | None = None
    cache_bust_jsonpath: str | None = None
    cache_bust_diff: str | None = None
    cache_bust_wasted_tokens: int | None = None
    cache_bust_cost_usd: float | None = None
