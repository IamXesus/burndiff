"""Compare provider prefixes using normalized usage as evidence of cache loss."""

import difflib
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime

from burndiff.ir.models import Turn, Usage
from burndiff.ir.scrub import content_text

from .pricing import PricingCatalog, wasted_usd

MESSAGE_KEYS = {
    "openai_chat": "messages",
    "openai_responses": "input",
    "anthropic": "messages",
    "gemini": "contents",
}


def messages(provider: str, request: dict) -> list:
    value = request.get(MESSAGE_KEYS[provider])
    if isinstance(value, str):
        return [value]
    return value if isinstance(value, list) else []


def _is_system(item: object) -> bool:
    return isinstance(item, dict) and item.get("role") in ("system", "developer")


def lineage_hashes(provider: str, request: dict) -> list[str]:
    return [
        hashlib.sha256(content_text(item).encode()).hexdigest()
        for item in messages(provider, request)
        if not _is_system(item)
    ]


def _prefix(provider: str, request: dict, length: int) -> dict:
    key = MESSAGE_KEYS[provider]
    prompt = messages(provider, request)
    if provider == "openai_chat":
        # Keep system message placement part of the comparable prefix.
        history = []
        system = []
        for index, item in enumerate(prompt):
            if _is_system(item):
                system.append({"position": index, "message": item})
            elif len(history) == length:
                break
            else:
                history.append(item)
        return {"tools": request.get("tools"), "system": system, key: history}

    system_key = {
        "openai_responses": "instructions",
        "anthropic": "system",
        "gemini": "systemInstruction",
    }[provider]
    system = request.get(system_key)
    if provider == "anthropic" and isinstance(system, str):
        system = [system]
    prefix = {"tools": request.get("tools"), system_key: system, key: prompt[:length]}
    if provider == "anthropic":
        prefix["cache_control"] = request.get("cache_control")
    if provider == "gemini":
        prefix["cachedContent"] = request.get("cachedContent")
    return prefix


def _first_path(left: object, right: object, path: str = "") -> str | None:
    if type(left) is type(right):
        if isinstance(left, dict):
            keys = dict.fromkeys([*left, *right])
            for key in sorted(keys) if path else keys:
                part = (
                    ("." + key if path else key)
                    if key.isidentifier()
                    else f"[{json.dumps(key)}]"
                )
                at = path + part
                if key not in left or key not in right:
                    return at
                if changed := _first_path(left[key], right[key], at):
                    return changed
            return None
        if isinstance(left, list):
            for index, (a, b) in enumerate(zip(left, right, strict=False)):
                if changed := _first_path(a, b, f"{path}[{index}]"):
                    return changed
            return (
                f"{path}[{min(len(left), len(right))}]"
                if len(left) != len(right)
                else None
            )
        if content_text(left) == content_text(right):
            return None
    return path or "$"


def _diff(left: dict, right: dict) -> str:
    def lines(prefix: dict) -> list[bytes]:
        # Keep the canonical top-level prefix order and sort nested object keys.
        ordered = {
            key: json.loads(content_text(value))
            if not isinstance(value, str)
            else value
            for key, value in prefix.items()
        }
        text = json.dumps(ordered, ensure_ascii=False, indent=2)
        return (text + "\n").encode().splitlines(keepends=True)

    return b"".join(
        difflib.diff_bytes(
            difflib.unified_diff,
            lines(left),
            lines(right),
            b"previous",
            b"current",
            n=5,
        )
    ).decode()


@dataclass(frozen=True)
class PreviousCall:
    usage: Usage
    timestamp: str | None
    request: dict | None = None
    ttl: int | None = None
    is_compaction: bool = False


def _elapsed(previous: str | None, current: str | None) -> float:
    if previous and current:
        try:
            return (
                datetime.fromisoformat(current) - datetime.fromisoformat(previous)
            ).total_seconds()
        except (ValueError, TypeError):
            pass
    return 0


def _structural(
    provider: str, previous: dict | None, current: dict | None
) -> tuple[str | None, str | None, str | None]:
    if previous is None or current is None or provider not in MESSAGE_KEYS:
        return None, None, None
    if provider == "openai_responses" and (
        current.get("previous_response_id") or previous.get("previous_response_id")
    ):
        return None, None, None
    if provider == "gemini" and previous.get("cachedContent") != current.get(
        "cachedContent"
    ):
        return "cached_content_changed", None, None
    if provider == "gemini" and current.get("cachedContent"):
        return None, None, None

    history_length = (
        len(lineage_hashes(provider, previous))
        if provider == "openai_chat"
        else len(messages(provider, previous))
    )
    left = _prefix(provider, previous, history_length)
    right = _prefix(provider, current, history_length)
    path = _first_path(left, right)
    if path is None:
        return None, None, None

    if path.startswith("tools"):
        a, b = left["tools"], right["tools"]
        if (
            isinstance(a, list)
            and isinstance(b, list)
            and sorted(map(content_text, a)) == sorted(map(content_text, b))
        ):
            return "tool_order_changed", "tools", _diff(left, right)
        reason = "tools_changed"
    elif path.startswith(("system", "instructions")):
        reason = "system_changed"
    else:
        reason = "compaction_or_history_edit"
    return reason, path, _diff(left, right)


def analyze_cache(
    turn: Turn,
    previous: PreviousCall,
    request: dict | None = None,
    *,
    catalog: PricingCatalog | None = None,
) -> None:
    usage = turn.usage
    assert usage is not None
    baseline = previous.usage.cached_read_tokens + previous.usage.cache_write_tokens
    comparable = (
        baseline >= 1024 and previous.usage.source == usage.source == "provider"
    )
    confirmed = comparable and usage.cached_read_tokens * 5 < baseline * 4
    if comparable and not confirmed:
        return

    if (
        confirmed
        and previous.ttl
        and _elapsed(previous.timestamp, turn.timestamp) >= previous.ttl
    ):
        reason, path, diff = "ttl_expired", None, None
    elif confirmed and (previous.is_compaction or turn.is_compaction):
        reason, path, diff = "compaction", None, None
    else:
        reason, path, diff = _structural(turn.provider, previous.request, request)

    if not confirmed:
        if reason and path is not None:
            turn.cache_bust_reason = "prefix_drift_unconfirmed"
            turn.cache_bust_jsonpath = path
            turn.cache_bust_diff = diff
        return

    turn.cache_bust_confirmed = True
    turn.cache_bust_reason = reason or "prefix_unavailable"
    turn.cache_bust_jsonpath = path
    turn.cache_bust_diff = diff
    turn.cache_bust_wasted_tokens = baseline - usage.cached_read_tokens
    turn.cache_bust_cost_usd = wasted_usd(
        turn.model, usage, turn.cache_bust_wasted_tokens, catalog
    )
