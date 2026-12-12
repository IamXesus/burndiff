"""Allowlisted, versioned projection of a single Replay selection."""

from burndiff import __version__
from burndiff.analysis.problems import SAFE_TOOLS


def evidence_export(page: dict) -> dict:
    target = page["target"]
    turn_id = int(target.split(":")[1])
    turn = next(item for item in page["turns"] if item["turn_id"] == turn_id)
    source = turn["source"]
    usage = turn["usage_source"]
    operations = page["operations"]
    items = [
        {
            "id": item["id"],
            "event": item["event"],
            "tool": item["tool"] if item["tool"] in SAFE_TOOLS else None,
            "direct_tokens": item["direct_tokens"]
            if type(item["direct_tokens"]) is int
            else None,
            "error_observed": item["is_error"],
            "exit_code": item["exit_code"],
        }
        for item in operations["items"]
    ]
    return {
        "schema_version": 1,
        "burndiff_version": __version__,
        "scope": {
            "run_id": page["id"],
            "session_id": turn["session_id"],
            "turn_id": turn_id,
            "target": target,
        },
        "provenance": {
            "source": source
            if source in {"demo", "proxy", "codex", "claude", "antigravity"}
            else "unknown",
            "paired_copy": turn["paired_copy"],
            "usage": usage if usage in {"provider", "estimated", "truncated"} else "unknown",
        },
        "coverage": {
            "run_turns": page["total"],
            "turn_operations": operations["total"],
            "offset": operations["offset"],
            "included": len(items),
            "sized": sum(item["direct_tokens"] is not None for item in items),
            "omitted": operations["total"] - len(items),
        },
        "turn": {
            "total_tokens": turn["total_tokens"] if usage in {"provider", "estimated"} else None,
            "http_status": turn["status_code"],
            "cache_bust": turn["cache_bust"],
            "compaction": turn["is_compaction"],
        },
        "operations": items,
        "assumptions": ["local_ids", "zero_based_operations", "block_sizes_estimated", "null_is_unknown", "errors_not_causes"],
        "omissions": ["content", "arguments", "paths", "labels", "provider_ids", "configuration", "other_turns"],
    }
