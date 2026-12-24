"""Published task costs (v1.98.0): cited, tied to the price they belong to, and never a ranking input."""
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from mcp.tools.predict_cost import PredictCostTool  # noqa: E402
from mcp.tools.tool_manager import ToolManager  # noqa: E402
from src.models.pricing import PricingMetrics  # noqa: E402
from src.services import task_costs as tc  # noqa: E402

DOC = json.loads((project_root / "data" / "task_costs.json").read_text(encoding="utf-8"))


def _model(name="claude-fable-5-2", provider="Anthropic", price=(8, 40)):
    return PricingMetrics(model_name=name, provider=provider, cost_per_input_token=price[0] / 1e6,
                          cost_per_output_token=price[1] / 1e6, context_window=200000)


def _attached(*models):
    tc.attach_task_costs(models)
    return list(models)


class TestDataFile:
    def test_every_test_cites_its_source(self):
        for test in DOC["tests"]:
            assert test["url"].startswith("https://")
            assert test["credit"] and test["cost_basis"] and test["score_meaning"]
            assert test["published_on"] <= test["read_on"]

    def test_levels_are_known_and_positive(self):
        for test in DOC["tests"]:
            for r in test["results"]:
                assert r["levels"] and set(r["levels"]) <= set(tc.EFFORT_LEVELS)
                assert all(v["cost_usd"] > 0 and 0 <= v["score"] <= 100 for v in r["levels"].values())

    def test_one_result_per_model_in_a_test(self):
        for test in DOC["tests"]:
            keys = [(r["provider"], r["model_name"]) for r in test["results"]]
            assert len(keys) == len(set(keys))


class TestAttach:
    def test_published_levels_in_order(self):
        (m,) = _attached(_model())
        (costs,) = m.task_costs
        assert [level.effort for level in costs.levels] == list(tc.EFFORT_LEVELS)
        xhigh, top = costs.levels[-2:]
        assert (xhigh.cost_usd, top.cost_usd) == (14.19, 44.70)
        assert top.score < xhigh.score

    def test_a_level_nobody_published_is_left_out(self):
        (m,) = _attached(_model("gemini-4-neon", "Google", (3, 15)))
        assert [level.effort for level in m.task_costs[0].levels] == ["low", "medium", "high", "xhigh"]

    @pytest.mark.parametrize("model", [
        _model(provider="Amazon Bedrock"),          # another host, even at the same price
        _model(price=(4, 20)),                      # the price changed after the test
        _model("claude-fable-5-1"),                 # a neighbour with no result of its own
        _model("claude-fable-5-2-preview"),
    ])
    def test_nothing_is_borrowed(self, model):
        assert _attached(model)[0].task_costs is None

    def test_a_price_change_takes_an_old_result_off(self):
        (m,) = _attached(_model())
        m.cost_per_output_token = 50 / 1e6
        assert _attached(m)[0].task_costs is None

    def test_omitted_from_the_response_when_none(self):
        assert "task_costs" not in _attached(_model("other"))[0].model_dump()

    def test_missing_or_broken_file_serves_nothing(self, monkeypatch, tmp_path):
        from src.config.settings import settings
        bad = tmp_path / "bad.json"
        for text in (None, "{", '{"tests": [{"test": "x"}]}'):
            if text is not None:
                bad.write_text(text, encoding="utf-8")
            tc._cache.clear()
            monkeypatch.setattr(settings, "task_costs_path", str(bad))
            assert _attached(_model())[0].task_costs is None


class TestCompareAtEffort:
    def test_cheapest_first_within_one_test(self):
        models = _attached(_model(), _model("claude-sonnet-5-6", price=(2, 10)), _model("other"))
        (table,) = tc.compare_at_effort(models, "max")
        assert [r["model_name"] for r in table["results"]] == ["claude-sonnet-5-6", "claude-fable-5-2"]
        assert table["url"] and table["effort"] == "max"

    def test_tests_are_never_mixed(self, monkeypatch, tmp_path):
        from src.config.settings import settings
        second = {**DOC["tests"][0], "test": "Another test"}
        path = tmp_path / "two.json"
        path.write_text(json.dumps({"tests": [DOC["tests"][0], second]}), encoding="utf-8")
        monkeypatch.setattr(settings, "task_costs_path", str(path))
        tables = tc.compare_at_effort(_attached(_model()), "low")
        assert [t["test"] for t in tables] == ["FrontierCode 2.0", "Another test"]
        assert all(len(t["results"]) == 1 for t in tables)

    def test_no_empty_tables(self):
        models = _attached(_model("gemini-4-neon", "Google", (3, 15)))
        assert tc.compare_at_effort(models, "max") == []


class TestPredictCost:
    @pytest.fixture
    def tool(self):
        t = PredictCostTool()
        models = _attached(_model(), _model("claude-sonnet-5-6", price=(2, 10)), _model("cheap", "Other", (0.1, 0.2)))
        t.service = MagicMock(get_all_pricing_async=AsyncMock(return_value=(models, [])))
        with patch("mcp.tools.predict_cost.enrich_models", AsyncMock(side_effect=lambda x: x)):
            yield t

    @pytest.mark.asyncio
    async def test_effort_never_changes_the_estimate_or_the_ranking(self, tool):
        plain = await tool.execute({"prompt": "write code for a parser"})
        for effort in tc.EFFORT_LEVELS:
            result = await tool.execute({"prompt": "write code for a parser", "effort": effort})
            for key in ("ranked_models", "cheapest_pick", "best_value_pick", "estimated_output_tokens"):
                assert result[key] == plain[key]
        assert plain["effort"] is None and plain["published_task_costs"] is None

    @pytest.mark.asyncio
    async def test_effort_lists_every_model_with_a_result(self, tool):
        result = await tool.execute({"prompt": "write code for a parser", "effort": "xhigh", "top_n": 1})
        assert [m["model_name"] for m in result["ranked_models"]] == ["cheap"]
        assert result["ranked_models"][0]["task_costs"] is None
        costs = {r["model_name"]: r["cost_usd"] for r in result["published_task_costs"][0]["results"]}
        assert costs == {"claude-sonnet-5-6": 1.61, "claude-fable-5-2": 14.19}

    @pytest.mark.asyncio
    async def test_unknown_effort_is_an_error(self, tool):
        result = await tool.execute({"prompt": "hello", "effort": "extreme"})
        assert result["success"] is False and "extreme" in result["error"]

    def test_the_schema_offers_the_same_levels(self):
        schema = ToolManager().tools["predict_cost"]["input_schema"]["properties"]["effort"]
        assert tuple(schema["enum"]) == tc.EFFORT_LEVELS


@pytest.mark.asyncio
async def test_the_server_still_sells_every_model_in_the_file():
    """A renamed or repriced model would silently lose its published cost."""
    from scripts.measure_speeds import load_targets
    from src.services.base_provider import BasePricingProvider
    want = {(r["provider"], r["model_name"]) for t in DOC["tests"] for r in t["results"]}
    listed = {p: tuple(name for q, name in want if q == p) for p, _ in want}
    # load_targets also prices the models only a provider's live list knows about
    with patch.object(BasePricingProvider, "_fetch_live_model_ids", new=AsyncMock(return_value=None)):
        targets, left_out = await load_targets(listed)
    assert left_out == []
    assert {(t.model.provider, t.model.model_name) for t in targets if t.model.task_costs} == want
