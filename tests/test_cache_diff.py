from datetime import UTC, datetime, timedelta

import pytest

from burndiff.analysis.cache_diff import PreviousCall, analyze_cache, lineage_hashes
from burndiff.ir.models import Session, Turn, Usage

START = datetime(2026, 1, 1, tzinfo=UTC)
USER = {"role": "user", "content": "u1"}


def _analyze(
    before,
    after,
    *,
    read=16_000,
    write=4000,
    current=0,
    elapsed=10,
    ttl=300,
    provider="anthropic",
    input_total=20_000,
    compact=False,
    previous_source="provider",
    current_source="provider",
):
    previous = PreviousCall(
        Usage(input_total, 1, read, write, previous_source),
        START.isoformat(),
        before,
        ttl,
    )
    turn = Turn(
        Session(),
        1,
        provider,
        timestamp=(START + timedelta(seconds=elapsed)).isoformat(),
        model="claude-sonnet-4-20250514",
        usage=Usage(20_000, 10, current, source=current_source),
        is_compaction=compact,
    )
    analyze_cache(turn, previous, after)
    return turn


def test_proven_write_baseline_matches_first_changed_system_bytes():
    previous = {"system": "прежний", "messages": [USER]}
    current = {"system": "новый", "messages": [USER, {"role": "user", "content": "u2"}]}
    turn = _analyze(previous, current, read=0, write=8000)
    assert turn.cache_bust_confirmed
    assert turn.cache_bust_reason == "system_changed"
    assert turn.cache_bust_jsonpath == "system[0]"
    assert '-    "прежний"\n+    "новый"\n' in turn.cache_bust_diff
    assert '"u2"' not in turn.cache_bust_diff
    assert turn.cache_bust_wasted_tokens == 8000
    assert turn.cache_bust_cost_usd == pytest.approx(0.0216)


def test_ttl_and_tool_reorder_use_read_plus_write_baseline():
    before = {"tools": [{"name": "one"}, {"name": "two"}], "messages": [USER]}
    after = {**before, "tools": before["tools"][::-1]}
    reordered = _analyze(before, after)
    assert reordered.cache_bust_confirmed
    assert reordered.cache_bust_reason == "tool_order_changed"
    assert reordered.cache_bust_jsonpath == "tools"
    assert reordered.cache_bust_wasted_tokens == 20_000
    expired = _analyze(before, before, elapsed=360)
    assert expired.cache_bust_confirmed
    assert expired.cache_bust_reason == "ttl_expired"
    assert expired.cache_bust_wasted_tokens == 20_000
    assert expired.cache_bust_jsonpath is expired.cache_bust_diff is None
    long_ttl = _analyze(before, after, elapsed=360, ttl=3600)
    assert long_ttl.cache_bust_reason == "tool_order_changed"


@pytest.mark.parametrize("total,read", [(300, 0), (20_000, 0), (20_000, 1023)])
def test_no_loss_attribution_without_proven_1024_token_baseline(total, read):
    turn = _analyze(
        {"system": "s1"}, {"system": "s2"}, input_total=total, read=read, write=0
    )
    assert not turn.cache_bust_confirmed
    assert turn.cache_bust_reason == "prefix_drift_unconfirmed"
    assert turn.cache_bust_wasted_tokens is turn.cache_bust_cost_usd is None


def test_strict_eighty_percent_threshold():
    assert not _analyze(
        None, None, read=1025, write=0, current=820
    ).cache_bust_confirmed
    lower = _analyze(None, None, read=1025, write=0, current=819)
    assert lower.cache_bust_confirmed
    assert lower.cache_bust_wasted_tokens == 206
    assert _analyze(None, None, read=1024, write=0).cache_bust_confirmed


@pytest.mark.parametrize(
    ("previous_source", "current_source"),
    [("provider", "estimated"), ("provider", "truncated"), ("truncated", "provider")],
)
def test_cache_loss_requires_provider_usage_on_both_turns(
    previous_source, current_source
):
    turn = _analyze(
        {"system": "s1"},
        {"system": "s2"},
        read=2000,
        write=0,
        previous_source=previous_source,
        current_source=current_source,
    )
    assert not turn.cache_bust_confirmed
    assert turn.cache_bust_reason == "prefix_drift_unconfirmed"
    assert turn.cache_bust_jsonpath == "system[0]"
    assert turn.cache_bust_wasted_tokens is turn.cache_bust_cost_usd is None


@pytest.mark.parametrize(
    ("provider", "previous", "current", "compact", "reason"),
    [
        (
            "openai_responses",
            {"input": [USER]},
            {"previous_response_id": "resp_a"},
            False,
            "prefix_unavailable",
        ),
        (
            "gemini",
            {"cachedContent": "cached/a"},
            {"cachedContent": "cached/a"},
            False,
            "prefix_unavailable",
        ),
        (
            "gemini",
            {"cachedContent": "cached/a"},
            {"cachedContent": "cached/b"},
            False,
            "cached_content_changed",
        ),
        ("anthropic", None, None, False, "prefix_unavailable"),
        ("anthropic", None, None, True, "compaction"),
    ],
)
def test_proven_loss_when_prefix_bytes_unavailable(
    provider, previous, current, compact, reason
):
    turn = _analyze(previous, current, provider=provider, compact=compact)
    assert turn.cache_bust_confirmed
    assert turn.cache_bust_reason == reason
    assert turn.cache_bust_wasted_tokens == 20_000
    assert turn.cache_bust_jsonpath is turn.cache_bust_diff is None


def test_lineage_excludes_system_developer_and_tool_definitions():
    base = {"messages": [USER]}
    changed = {
        "messages": [
            {"role": "system", "content": "s2"},
            USER,
            {"role": "developer", "content": "d2"},
        ],
        "tools": [{"name": "changed"}],
    }
    assert lineage_hashes("openai_chat", base) == lineage_hashes("openai_chat", changed)
    assert lineage_hashes("openai_chat", base) != lineage_hashes(
        "openai_chat", {"messages": [{"role": "user", "content": "other"}]}
    )
