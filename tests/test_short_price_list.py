"""v1.109.0: get_all_pricing answers short by default, and in full when asked.

The full catalogue passed 800,000 characters, more than an AI assistant accepts from one tool
call, so the prices never reached it.
"""
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from mcp.tools.get_all_pricing import GetAllPricingTool  # noqa: E402
from mcp.tools.tool_manager import ToolManager  # noqa: E402
from src.services.base_provider import BasePricingProvider  # noqa: E402
from src.services.pricing_aggregator import PricingAggregatorService  # noqa: E402

# Claude Code accepts 25,000 tokens by default. Two characters a token is a pessimistic count for
# this text, so an answer under this size fits with any common tokenizer.
MAX_SHORT_CHARS = 50_000


@pytest.fixture(scope="module")
def tool():
    """The tool on the stored catalogue, with no network."""
    with patch.object(BasePricingProvider, "_fetch_live_model_ids", new=AsyncMock(return_value=None)):
        catalogue = asyncio.run(PricingAggregatorService().get_all_pricing_async())
    return GetAllPricingTool(MagicMock(get_all_pricing_async=AsyncMock(return_value=catalogue)))


def _run(tool, **arguments):
    return asyncio.run(tool.execute(arguments))


def _sent(result):
    """The text both MCP transports send."""
    return json.dumps(result, indent=2)


def _names(result):
    named = [n for models in result["prices"].values() for n in models]
    return named + [n for plans in result.get("monthly_plans", {}).values() for n in plans]


def test_default_is_short_and_fits_an_assistant(tool):
    short = _run(tool)
    assert short["success"] is True and short["detail"] == "short"
    assert len(_sent(short)) < MAX_SHORT_CHARS
    assert len(_sent(short)) * 10 < len(_sent(_run(tool, detail="full")))


@pytest.mark.parametrize("currency", ["EUR", "JPY", "KRW", "INR"])
def test_short_fits_in_other_currencies_too(tool, currency):
    short = _run(tool, currency=currency)
    assert short["unit"].startswith(f"{currency} per 1M tokens")
    assert short["currency_conversion"]["currency"] == currency
    assert len(_sent(short)) < MAX_SHORT_CHARS
    assert "e+" not in _sent(short["prices"])


def test_short_leaves_no_model_out(tool):
    short, full = _run(tool), _run(tool, detail="full")
    assert sorted(_names(short)) == sorted(m["model_name"] for m in full["models"])
    assert short["total_models"] == full["total_models"] == len(_names(short))


def test_short_prices_match_the_full_ones(tool):
    prices = _run(tool)["prices"]
    checked = 0
    for m in _run(tool, detail="full")["models"]:
        shown = prices.get(m["provider"], {}).get(m["model_name"])
        if shown is None:
            continue
        inp, out = (float(v) for v in shown.removesuffix(" *").split(" / "))
        assert inp == pytest.approx(m["cost_per_input_token"] * 1e6, abs=1e-6), m["model_name"]
        assert out == pytest.approx(m["cost_per_output_token"] * 1e6, abs=1e-6), m["model_name"]
        assert shown.endswith(" *") == bool(m["price_is_stale"]), m["model_name"]
        checked += 1
    assert checked > 500


def test_monthly_plans_are_named_without_a_token_price(tool):
    short = _run(tool)
    assert "cursor-pro" in short["monthly_plans"]["Cursor"]
    assert "Cursor" not in short["prices"]
    assert "get_ide_pricing" in short["monthly_plans_note"]


def test_restricted_models_are_named(tool):
    assert "claude-mythos-5-2" in _run(tool)["approved_organizations_only"]


def test_full_keeps_every_field_it_had(tool):
    full = _run(tool, detail="full")
    assert set(full) == {"success", "total_models", "models", "providers", "timestamp"}
    assert {
        "model_name", "provider", "cost_per_input_token", "cost_per_output_token",
        "cost_per_cached_input_token", "throughput", "latency_ms", "speed_source_kind", "context_window",
        "currency", "unit", "use_cases", "strengths", "best_for", "cost_at_10k_tokens",
        "cost_at_100k_tokens", "cost_at_1m_tokens", "estimated_time_1m_tokens", "source", "price_as_of",
        "price_is_stale", "price_confirmed", "price_source_kind", "registry_key",
    } <= set(full["models"][0])


@pytest.mark.parametrize("detail", ["short", "full"])
def test_provider_and_name_filters(tool, detail):
    def providers(result):
        return set(result["prices"]) if detail == "short" else {m["provider"] for m in result["models"]}

    assert providers(_run(tool, detail=detail, provider="openai")) == {"OpenAI"}
    assert providers(_run(tool, detail=detail, provider="bedrock")) == {"Amazon Bedrock"}
    hit = _run(tool, detail=detail, model_contains="OPUS-5-6", provider="Anthropic")
    assert hit["total_models"] == 1 and len(_sent(hit)) < 10_000


@pytest.mark.parametrize("detail", ["short", "full"])
def test_no_match_names_the_providers(tool, detail):
    miss = _run(tool, detail=detail, provider="nobody")
    assert miss["success"] is True and miss["total_models"] == 0
    assert "OpenAI" in miss["note"]


def test_unknown_detail_is_refused(tool):
    refused = _run(tool, detail="everything")
    assert refused["success"] is False and refused["error_type"] == "invalid_detail"


def test_the_tool_tells_an_assistant_how_to_get_the_rest():
    meta = ToolManager().tools["get_all_pricing"]
    assert "detail='full'" in meta["description"]
    props = meta["input_schema"]["properties"]
    assert props["detail"]["enum"] == ["short", "full"] and props["detail"]["default"] == "short"
    assert {"provider", "model_contains", "currency", "country"} <= set(props)
    assert meta["input_schema"]["required"] == []
