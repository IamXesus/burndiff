import pytest

from burndiff.analysis.pricing import cost_usd, price_for, wasted_usd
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
