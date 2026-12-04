import json

import pytest

from burndiff.analysis.pricing import (
    Price,
    cost_usd,
    load_pricing,
    price_for,
    resolve_bust_cost,
    resolve_turn_cost,
    wasted_usd,
)
from burndiff.ir.models import Usage


def test_offline_prices_accept_dated_model_names_and_bill_each_component():
    usage = Usage(20_000, 1000, 5000, 8000)
    assert cost_usd("claude-sonnet-4-20250514", usage, 3000) == pytest.approx(0.07425)
    assert wasted_usd("claude-sonnet-4-20250514", usage, 8000) == pytest.approx(0.0216)

    assert cost_usd("gpt-4.1-2025-04-14", Usage(2000, 100, 1500)) == pytest.approx(
        0.00255
    )
    assert cost_usd("gpt-4.1-2025-04-14", Usage(2000, 100, source="estimated")) == (
        pytest.approx(0.0048)
    )
    assert price_for("models/gemini-2.5-pro", 200_000).output == 10
    assert price_for("models/gemini-2.5-pro", 200_001).output == 15
    assert price_for("gemini-2.5-flash-preview-05-20") == price_for("gemini-2.5-flash")
    assert cost_usd("synthetic-unknown", usage) is None
    assert cost_usd("gpt-4.1", Usage(source="truncated")) is None


@pytest.mark.parametrize(
    ("model", "tokens", "expected"),
    [
        ("openai/models/gpt-5.1-latest", 0, (1.25, 0.125, 1.25, 1.25, 10)),
        ("gpt-5.2", 0, (1.75, 0.175, 1.75, 1.75, 14)),
        ("gpt-5.4", 272_000, (2.50, 0.25, 2.50, 2.50, 15)),
        ("gpt-5.4", 272_001, (5, 0.50, 5, 5, 22.50)),
        ("gemini-3.1-pro-preview", 200_001, (4, 0.40, 4, 4, 18)),
        ("google/gemini-3-pro", 200_000, (2, 0.20, 2, 2, 12)),
        ("gemini/gemini-3-pro:thinking@20260101", 200_001, (4, 0.40, 4, 4, 18)),
        ("gemini-3-flash-preview", 0, (0.50, 0.05, 0.50, 0.50, 3)),
        ("claude-opus-5-5-high", 0, (4, 0.20, 5, 8, 20)),
        ("anthropic/claude-sonnet-4.6-20260101", 0, (3, 0.30, 3.75, 6, 15)),
        *[
            (alias, 200_000, (2, 0.20, 2, 2, 12))
            for alias in (
                "gemini-4-neon-xhigh",
                "gemini-4-hydrogen-high",
                "gemini-4-argon-high",
                "neon",
                "hydrogen",
                "argon",
            )
        ],
        ("vertex_ai/gemini-4-neon-medium", 200_001, (4, 0.40, 4, 4, 18)),
        *[
            (alias, 0, (1.75, 0.175, 1.75, 1.75, 14))
            for alias in (
                "gpt-6.1-sol",
                "gpt-6.2-sol",
                "gpt-6.2-astra",
                "gpt-6.1-terra",
                "sol",
                "astra",
                "terra",
            )
        ],
    ],
)
def test_official_and_estimated_prices(model, tokens, expected, tmp_path, monkeypatch):
    monkeypatch.setenv("BURNDIFF_PRICING_PATH", str(tmp_path / "missing.toml"))
    assert price_for(model, tokens) == Price(*expected)


def test_pricing_snapshots_alias_cycles_and_stored_cost_priority(tmp_path, monkeypatch):
    path = tmp_path / "pricing.toml"
    monkeypatch.setenv("BURNDIFF_PRICING_PATH", str(path))
    default = load_pricing()
    path.write_text(
        """
        [aliases]
        "openai/gpt-5.2" = "custom"
        neon = "vertex_ai/gemini-3.1-pro"
        loop = "other"
        other = "loop"
        sol = "sol"

        [models.custom]
        input = 4
        cached_read = 1
        output = 10
        """,
        encoding="utf-8",
    )
    custom = load_pricing()
    assert price_for("neon", 200_001, custom) == Price(4, 0.40, 4, 4, 18)
    assert price_for("loop", catalog=custom) is None
    assert price_for("sol", catalog=custom) == price_for("gpt-5.2", catalog=default)
    turn = {
        "model": "gpt-5.2-high",
        "input_tokens": 1_000_000,
        "output_tokens": 0,
        "cached_read_tokens": 0,
        "cache_write_tokens": 0,
        "cache_write_1h": 0,
        "cache_bust_wasted_tokens": 500_000,
        "usage_source": "provider",
        "cost_usd": 0.0,
        "cache_bust_cost_usd": 0.0,
    }
    assert (resolve_turn_cost(turn, default), resolve_bust_cost(turn, default)) == (
        0.0,
        0.0,
    )
    assert (resolve_turn_cost(turn, custom), resolve_bust_cost(turn, custom)) == (
        4.0,
        1.5,
    )
    truncated = dict(turn, usage_source="truncated")
    assert resolve_turn_cost(truncated, custom) is None
    assert resolve_bust_cost(truncated, custom) is None
    assert wasted_usd("gpt-5.2", Usage(source="truncated"), 500, custom) is None
    path.write_text("[models.", encoding="utf-8")
    assert price_for("gpt-5.2") == price_for("gpt-5.2", catalog=default)
    assert price_for("gpt-5.2", catalog=custom) == Price(4, 1, 4, 4, 10)


def test_pricing_prefers_env_then_json_then_toml_when_json_is_absent(
    tmp_path, monkeypatch
):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("BURNDIFF_PRICING_PATH", raising=False)
    directory = tmp_path / ".burndiff"
    directory.mkdir()
    (directory / "pricing.toml").write_text(
        "[models.gpt-5]\ninput=9\ncached_read=1\noutput=3\n"
    )
    default_json = directory / "pricing.json"
    default_json.write_text(
        json.dumps(
            {
                "models": {"gpt-5": {"input": 7, "cached_read": 1, "output": 3}},
            }
        )
    )
    override = tmp_path / "custom.rates"
    override.write_text(
        json.dumps(
            {
                "models": {"gpt-5": {"input": 5, "cached_read": 1, "output": 3}},
            }
        )
    )
    monkeypatch.setenv("BURNDIFF_PRICING_PATH", str(override))
    assert price_for("gpt-5").input == 5
    monkeypatch.delenv("BURNDIFF_PRICING_PATH")
    assert price_for("gpt-5").input == 7
    default_json.write_text("{broken")
    assert price_for("gpt-5").input == 1.25
    default_json.unlink()
    assert price_for("gpt-5").input == 9


@pytest.mark.parametrize(
    "model",
    [
        "Qwen3",
        "RedHatAI/model",
        "model-nvfp4",
        "model-oq4-k",
        "ollama/run",
        "vllm/run",
        "local/run",
    ],
)
def test_local_and_quantized_models_have_known_zero_cost(model, tmp_path, monkeypatch):
    monkeypatch.setenv("BURNDIFF_PRICING_PATH", str(tmp_path / "absent"))
    assert cost_usd(model, Usage(10_000, 100)) == 0.0
