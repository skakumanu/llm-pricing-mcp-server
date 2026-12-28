"""v1.93.0: estimates and comparisons show every provider that sells a model.

One name can be sold by several providers at different prices. estimate_cost used
the first match and compare_costs the last, so they disagreed and could both miss
the cheapest. Both now price at the cheapest provider and list the rest.
"""
from unittest.mock import AsyncMock, MagicMock

import pytest

from mcp.tools.compare_costs import CompareCostsTool
from mcp.tools.estimate_cost import EstimateCostTool
from src.models.pricing import PricingMetrics
from src.services.cost_calculator import RequestSize, rank_offers
from src.services.pricing_aggregator import PricingAggregatorService, offers_by_name


def _pm(name, provider, inp, out):
    return PricingMetrics(model_name=name, provider=provider, cost_per_input_token=inp / 1e6,
                          cost_per_output_token=out / 1e6, pricing_model="per_token")


CATALOGUE = [
    _pm("gpt-4o", "OpenAI", 2.5, 10),
    _pm("Shared-Model", "MidHost", 0.5, 0.5),
    _pm("shared-model", "CheapHost", 0.2, 0.3),
    _pm("only-one", "MidHost", 1, 2),
    _pm("mix-model", "CheapInput", 0.1, 2),
    _pm("mix-model", "CheapOutput", 1, 0.2),
    _pm("gpt-4o", "Azure OpenAI", 2.5, 10),
    _pm("shared-model", "DearHost", 1.8, 1.8),
]
MILLION = {"input_tokens": 1_000_000, "output_tokens": 1_000_000}


def _service():
    svc = MagicMock()
    svc.get_all_pricing_async = AsyncMock(return_value=(CATALOGUE, []))
    svc.find_model_offers = AsyncMock(side_effect=lambda n: offers_by_name(CATALOGUE).get(n.lower(), []))
    return svc


async def _estimate(name, **kw):
    return await EstimateCostTool(_service()).execute({"model_name": name, **MILLION, **kw})


async def _compare(*names, **kw):
    return await CompareCostsTool(_service()).execute({"model_names": list(names), **MILLION, **kw})


@pytest.mark.asyncio
async def test_both_tools_use_the_cheapest_provider_and_list_the_rest():
    est = await _estimate("shared-model")
    row = (await _compare("shared-model"))["models"][0]
    for r in (est, row):
        assert r["provider"] == "CheapHost"
        assert r["total_cost"] == pytest.approx(0.5)
        assert [(o["provider"], o["total_cost"]) for o in r["provider_options"]] == [
            ("CheapHost", 0.5), ("MidHost", 1.0), ("DearHost", 3.6)]


@pytest.mark.asyncio
async def test_one_provider_keeps_the_old_shape():
    assert "provider_options" not in await _estimate("only-one")
    assert "provider_options" not in (await _compare("only-one"))["models"][0]


@pytest.mark.asyncio
async def test_equal_prices_keep_the_maker_first():
    assert (await _estimate("gpt-4o"))["provider"] == "OpenAI"
    assert (await _compare("gpt-4o"))["models"][0]["provider"] == "OpenAI"


def test_cheapest_depends_on_the_token_mix():
    offers = offers_by_name(CATALOGUE)["mix-model"]
    assert rank_offers(offers, RequestSize(1_000_000, 0))[0][0].provider == "CheapInput"
    assert rank_offers(offers, RequestSize(0, 1_000_000))[0][0].provider == "CheapOutput"
    assert rank_offers([], RequestSize(1, 1)) == []


@pytest.mark.asyncio
async def test_cheapest_model_uses_the_cheapest_provider():
    r = await _compare("only-one", "shared-model")
    assert r["cheapest_model"] == "shared-model"
    assert r["cost_range"]["min"] == pytest.approx(0.5)


@pytest.mark.asyncio
async def test_client_prices_the_model_where_it_can_run():
    catalogue = [_pm("gpt-4o", "OpenAI", 2.5, 10), _pm("gpt-4o", "CheapHost", 1, 1)]
    svc = MagicMock()
    svc.get_all_pricing_async = AsyncMock(return_value=(catalogue, []))
    r = await CompareCostsTool(svc).execute({"model_names": ["gpt-4o"], "client": "codex_cli", **MILLION})
    row = r["models"][0]
    assert row["runnable_in_client"] is True
    assert row["provider"] == "OpenAI"
    assert row["provider_options"][0]["provider"] == "CheapHost"


@pytest.mark.asyncio
async def test_local_currency_on_every_option():
    r = await _estimate("shared-model", currency="EUR")
    assert all(o["local_cost"]["currency"] == "EUR" for o in r["provider_options"])


@pytest.mark.asyncio
async def test_real_catalogue_tools_agree_and_never_hide_a_cheaper_provider():
    svc = PricingAggregatorService()
    models, _ = await svc.get_all_pricing_async()
    shared = {n: v for n, v in offers_by_name(models).items() if len(v) > 1}
    assert shared, "expected the catalogue to hold models sold by several providers"
    names = sorted(shared)
    rows = []
    for i in range(0, len(names), 50):
        rows += (await CompareCostsTool(svc).execute({"model_names": names[i:i + 50], **MILLION}))["models"]
    for name, row in zip(names, rows):
        cheapest = min((m.cost_per_input_token + m.cost_per_output_token) * 1e6 for m in shared[name])
        assert row["total_cost"] == pytest.approx(cheapest, abs=1e-5), name
        assert len(row["provider_options"]) == len(shared[name]), name
        est = await EstimateCostTool(svc).execute({"model_name": name, **MILLION})
        assert (est["provider"], est["total_cost"]) == (row["provider"], row["total_cost"]), name


def test_rest_estimate_and_batch_list_every_provider():
    from fastapi.testclient import TestClient
    from src.main import app
    client = TestClient(app)
    one = client.post("/cost-estimate", json={"model_name": "gpt-4o", **MILLION}).json()
    batch = client.post("/cost-estimate/batch", json={"model_names": ["gpt-4o"], **MILLION}).json()["models"][0]
    for r in (one, batch):
        totals = [o["total_cost"] for o in r["provider_options"]]
        assert len(totals) > 1 and totals == sorted(totals)
        assert r["total_cost"] == totals[0]
