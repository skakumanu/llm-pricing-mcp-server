"""Long prompt and batch prices, thinking and reused input in every cost estimate (v1.124.0)."""
import json
import math
import re
import shutil
import subprocess
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from mcp.tools.compare_costs import CompareCostsTool
from mcp.tools.estimate_cost import EstimateCostTool
from mcp.tools.predict_cost import PredictCostTool
from src.models.pricing import CostEstimateRequest, PriceRules, PricingMetrics
from src.services import price_rules as pr
from src.services.cost_calculator import (
    RequestSize, model_assumptions, rank_offers, request_cost, shared_assumptions, tokens_x,
)
from src.services.portfolio_optimizer import cost_per_request

ROOT = Path(__file__).resolve().parents[1]
DOC = json.loads((ROOT / "data" / "price_rules.json").read_text(encoding="utf-8"))
PAGE = (ROOT / "static" / "calculator" / "index.html").read_text(encoding="utf-8")
ENTRIES = [(p, n, e) for p, page in DOC["providers"].items() for n, e in page["models"].items()]


def _model(name="claude-haiku-5-5", provider="Anthropic", price=(0.1, 0.5), cached=None, window=1_000_000):
    m = PricingMetrics(
        model_name=name, provider=provider, cost_per_input_token=price[0] / 1e6, cost_per_output_token=price[1] / 1e6,
        cost_per_cached_input_token=None if cached is None else cached / 1e6, context_window=window)
    pr.attach_price_rules([m])
    return m


HAIKU = _model(cached=0.01)
OPUS = _model("claude-opus-5-6", price=(4, 20), cached=0.2)
SOL = _model("gpt-6.2-sol", "OpenAI", (2, 10), 0.1, 922_000)
PRO = _model("gemini-3.1-pro-preview", "Google", (2, 12), 0.2, 1_048_576)
GROK = _model("grok-4.7", "xAI", (2, 6), 0.5, 500_000)
UNREAD = _model("some-model", "Elsewhere", (1, 2))


class TestTheFile:
    @pytest.mark.parametrize("provider, name, entry", ENTRIES, ids=[f"{p}/{n}" for p, n, _ in ENTRIES])
    def test_entries_are_whole(self, provider, name, entry):
        page = DOC["providers"][provider]
        assert len(entry["price"]) == 2 and all(p > 0 for p in entry["price"])
        assert entry.get("url", page["url"]).startswith("https://")
        assert date.fromisoformat(entry.get("read_on", page["read_on"])) >= date(2026, 12, 1)
        assert 0 < entry.get("batch_x", 1) <= 1
        assert ("long_prompt_from" in entry) == ("long_input_x" in entry) == ("long_output_x" in entry)
        assert set(entry) - {"price", "next_price"} <= set(PriceRules.model_fields)

    def test_prices_agree_with_the_price_pages(self):
        pages = json.loads((ROOT / "data" / "price_pages.json").read_text(encoding="utf-8"))["providers"]
        for provider, name, entry in ENTRIES:
            seen = pages[provider]["prices"].get(name)
            assert seen is None or seen == entry["price"], (provider, name)

    def test_the_makers_own_examples(self):
        # Anthropic: 2,000 in, 3,000 thinking and a 500 answer on a $4 / $20 model cost $0.008 + $0.06 + $0.01
        cost = request_cost(OPUS, RequestSize(2_000, 500, 3_000))
        assert (cost.input_cost, cost.thinking_cost) == (pytest.approx(0.008), pytest.approx(0.06))
        assert cost.total_cost == pytest.approx(0.078)


class TestAttach:
    @pytest.mark.parametrize("model", [
        _model(provider="Databricks"), _model(price=(0.2, 0.5)), _model("claude-haiku-5-5-preview"),
    ])
    def test_nothing_is_borrowed(self, model):
        assert model.price_rules is None and "price_rules" not in model.model_dump()

    def test_a_price_change_takes_the_rule_off(self):
        m = _model()
        m.cost_per_input_token *= 2
        pr.attach_price_rules([m])
        assert m.price_rules is None

    def test_a_rule_holds_for_an_announced_price(self):
        old, new = (_model("gemini-3.8-flash", "Google", p) for p in ((0.75, 3.75), (1.5, 7.5)))
        assert old.price_rules == new.price_rules and new.price_rules.batch_x == 0.5

    def test_a_known_batch_price_means_batch_is_available(self):
        assert OPUS.batch_available and not UNREAD.batch_available

    def test_missing_or_broken_file_serves_nothing(self, monkeypatch, tmp_path):
        from src.config.settings import settings
        bad = tmp_path / "bad.json"
        for text in (None, "{", '{"providers": {"Anthropic": {}}}'):
            if text is not None:
                bad.write_text(text, encoding="utf-8")
            pr._cache.clear()
            monkeypatch.setattr(settings, "price_rules_path", str(bad))
            assert _model().price_rules is None


class TestRequestCost:
    def test_an_ordinary_request_costs_what_it_did(self):
        for m in (HAIKU, OPUS, SOL, UNREAD):
            assert request_cost(m, RequestSize(1_000, 500)).total_cost == \
                m.cost_per_input_token * 1_000 + m.cost_per_output_token * 500

    @pytest.mark.parametrize("model, last_normal, first_long, long_total", [
        (HAIKU, 100_000, 100_001, 100_001 * 0.5e-6 + 1_000 * 2.5e-6),
        (SOL, 272_000, 272_001, 272_001 * 4e-6 + 1_000 * 15e-6),
        (PRO, 200_000, 200_001, 200_001 * 4e-6 + 1_000 * 18e-6),
        (GROK, 199_999, 200_000, 200_000 * 4e-6 + 1_000 * 12e-6),
    ])
    def test_long_prices_start_where_the_maker_says(self, model, last_normal, first_long, long_total):
        normal = last_normal * model.cost_per_input_token + 1_000 * model.cost_per_output_token
        assert request_cost(model, RequestSize(last_normal, 1_000)).total_cost == pytest.approx(normal)
        assert request_cost(model, RequestSize(first_long, 1_000)).total_cost == pytest.approx(long_total)

    def test_no_long_price_where_the_maker_has_none(self):
        assert request_cost(OPUS, RequestSize(900_000, 0)).total_cost == pytest.approx(3.6)
        assert model_assumptions(OPUS, RequestSize(900_000, 0)) == []

    def test_more_than_the_model_can_read_is_several_requests(self):
        size = RequestSize(2_000_000, 0)
        assert request_cost(SOL, size).total_cost == pytest.approx(4)
        assert "several shorter requests" in model_assumptions(SOL, size)[0]

    def test_batch(self):
        size = RequestSize(1_000_000, 1_000_000, batch=True)
        assert request_cost(OPUS, size).total_cost == pytest.approx(12)
        assert request_cost(_model("grok-4.3", "xAI", (1.25, 2.5)), RequestSize(1_000, 1_000, batch=True)).total_cost \
            == pytest.approx(0.8 * 0.00375)
        assert request_cost(UNREAD, size).total_cost == pytest.approx(3)  # no batch price read: the normal one
        assert "batch price" in model_assumptions(UNREAD, size)[1]

    def test_reused_input(self):
        assert request_cost(OPUS, RequestSize(10_000, 0, cached_input_tokens=9_000)).input_cost == pytest.approx(0.0058)
        # Long prompt and batch change it too. Google gives reused input no batch discount on this model.
        assert request_cost(HAIKU, RequestSize(200_000, 0, cached_input_tokens=200_000)).input_cost == pytest.approx(0.01)
        assert request_cost(PRO, RequestSize(1_000, 0, cached_input_tokens=1_000, batch=True)).input_cost \
            == pytest.approx(0.0002)
        # No price of its own: the full price, and it says so
        size = RequestSize(1_000, 0, cached_input_tokens=1_000)
        assert request_cost(UNREAD, size).input_cost == pytest.approx(0.001)
        assert "full price" in model_assumptions(UNREAD, size)[0]

    def test_the_cheapest_can_change_with_a_long_prompt(self):
        other = _model("x", "Other", (0.2, 0.6))
        assert rank_offers([other, HAIKU], RequestSize(1_000, 100))[0][0] is HAIKU
        assert rank_offers([other, HAIKU], RequestSize(150_000, 100))[0][0] is other

    def test_workloads_use_the_same_sum(self):
        assert cost_per_request(HAIKU, 150_000, 0) == pytest.approx(0.075)


class TestAssumptions:
    def test_thinking_is_never_made_up(self):
        (line,) = shared_assumptions([OPUS], RequestSize(1, 1))
        assert "Leaves out thinking" in line and "$0.02" in line
        (line,) = shared_assumptions([OPUS], RequestSize(1, 1, 3_000))
        assert "3,000 tokens of thinking" in line

    def test_a_long_prompt_says_what_it_would_cost_split(self):
        (line,) = model_assumptions(HAIKU, RequestSize(150_000, 1_000))
        assert "over 100,000 tokens" in line and "$0.016" in line
        assert "of 200,000 or more" in model_assumptions(GROK, RequestSize(200_000, 0))[0]

    def test_an_unread_rule_is_named_only_for_long_prompts(self):
        assert model_assumptions(UNREAD, RequestSize(100_000, 0)) == []
        assert "haven't read" in model_assumptions(UNREAD, RequestSize(100_001, 0))[0]

    @pytest.mark.parametrize("name, times", [
        ("claude-opus-4-6", 1), ("claude-opus-4-7", 1.3), ("claude-sonnet-5", 1.3), ("claude-haiku-5-5", 1.3),
        ("anthropic/claude-sonnet-5.6", 1.3), ("claude-haiku-4-5-20251001", 1), ("claude-sonnet-4-20250514", 1),
        ("claude-3-opus", 1), ("gpt-6.2-sol", 1),
    ])
    def test_which_models_make_more_tokens(self, name, times):
        assert tokens_x(name) == times


class _Prices:
    def __init__(self, *models):
        self.models = list(models)

    async def find_model_offers(self, name):
        return [m for m in self.models if m.model_name == name]

    async def get_all_pricing_async(self, *_, **__):
        return self.models, []


class TestTools:
    @pytest.mark.asyncio
    async def test_estimate_cost(self):
        tool = EstimateCostTool(_Prices(OPUS))
        ask = {"model_name": "claude-opus-5-6", "input_tokens": 2_000, "output_tokens": 500, "thinking_tokens": 3_000}
        r = await tool.execute({**ask, "requests": 1_000, "per": "month"})
        assert (r["total_cost"], r["thinking_cost"]) == (0.078, 0.06)
        assert r["output_cost"] + r["input_cost"] == pytest.approx(r["total_cost"])
        assert r["over_time"]["costs"][0]["per_month"] == 78
        assert "3,000 of thinking" in r["answer"]
        assert (await tool.execute({**ask, "batch": True}))["total_cost"] == 0.039

    @pytest.mark.asyncio
    async def test_compare_costs(self):
        old = _model("claude-sonnet-4-6", price=(3, 15), cached=0.3)
        r = await CompareCostsTool(_Prices(HAIKU, OPUS, old)).execute({
            "model_names": ["claude-haiku-5-5", "claude-opus-5-6", "claude-sonnet-4-6"],
            "input_tokens": 150_000, "output_tokens": 0})
        rows = {m["model_name"]: m for m in r["models"]}
        assert "assumes" in rows["claude-haiku-5-5"] and "assumes" not in rows["claude-opus-5-6"]
        assert any("30% more tokens" in line for line in r["assumes"])

    @pytest.mark.asyncio
    @pytest.mark.parametrize("tool", [EstimateCostTool(_Prices(OPUS)), CompareCostsTool(_Prices(OPUS))])
    async def test_wrong_sizes_are_refused(self, tool):
        ask = {"model_name": "claude-opus-5-6", "model_names": ["claude-opus-5-6"], "input_tokens": 10, "output_tokens": 1}
        for wrong in ({"cached_input_tokens": 11}, {"thinking_tokens": -1}):
            assert (await tool.execute({**ask, **wrong}))["success"] is False

    @pytest.mark.asyncio
    async def test_predict_cost_counts_newer_claude_tokens_and_thinking(self, monkeypatch):
        monkeypatch.setattr("mcp.tools.predict_cost.count_tokens", lambda _: 1_000)

        async def as_is(models):
            return models
        monkeypatch.setattr("mcp.tools.predict_cost.enrich_models", as_is)
        old = _model("claude-sonnet-4-6", price=(3, 15), cached=0.3)
        ask = {"prompt": "x", "task_type": "code_generation", "thinking_tokens": 2_000}
        r = await PredictCostTool(_Prices(OPUS, old)).execute(ask)
        rows = {m["model_name"]: m["estimated_total_cost_usd"] for m in r["ranked_models"]}
        assert rows["claude-opus-5-6"] == pytest.approx(1_300 * 4e-6 + (585 + 2_000) * 20e-6)
        assert rows["claude-sonnet-4-6"] == pytest.approx(1_000 * 3e-6 + (450 + 2_000) * 15e-6)
        assert "2,000 tokens of thinking" in r["estimate_note"]

    def test_the_api_refuses_more_reused_input_than_input(self):
        with pytest.raises(ValidationError):
            CostEstimateRequest(model_name="m", input_tokens=1, output_tokens=1, cached_input_tokens=2)


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_calculator_page_does_the_same_sum():
    models = [HAIKU, OPUS, SOL, PRO, GROK, UNREAD]
    sizes = [RequestSize(i, 700, t, round(i * c), b)
             for i in (1_000, 100_000, 100_001, 200_000, 272_001, 600_000, 2_000_000)
             for t in (0, 3_000) for c in (0, 0.5) for b in (False, True)]
    cases = [[json.loads(m.model_dump_json()), dict(
        input=s.input_tokens, output=s.output_tokens, thinking=s.thinking_tokens, reused=s.cached_input_tokens, batch=s.batch)]
        for m in models for s in sizes]
    code = PAGE[PAGE.index("function bill("):PAGE.index("// What the total counts")]
    script = f"{code}\nconsole.log(JSON.stringify({json.dumps(cases)}.map(([m, use]) => bill(m, use).total)));"
    run = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert run.returncode == 0, run.stderr
    ours = [request_cost(m, s).total_cost for m in models for s in sizes]
    assert all(math.isclose(a, b, rel_tol=1e-9) for a, b in zip(json.loads(run.stdout), ours, strict=True))


def test_settings_point_at_the_copy_outside_the_volume():
    assert re.search(r'PRICE_RULES_PATH = "/app/vendored/data/price_rules\.json"', (ROOT / "fly.toml").read_text())
