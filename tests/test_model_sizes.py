"""Which models are small, and the filters that use it (src/services/model_sizes.py, v1.114.0)."""
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))
sys.path.insert(0, str(project_root / "scripts"))

import check_newest_models as check  # noqa: E402
from agent.tools import compact_pricing_result, compact_pricing_schema  # noqa: E402
from mcp.tools.get_all_pricing import GetAllPricingTool  # noqa: E402
from mcp.tools.get_performance_metrics import GetPerformanceMetricsTool  # noqa: E402
from mcp.tools.recommend_model import RecommendModelTool  # noqa: E402
from mcp.tools.tool_manager import ToolManager  # noqa: E402
from src.main import app  # noqa: E402
from src.models.pricing import SMALL_MAX_BILLION, PricingMetrics  # noqa: E402
from src.services.model_names import strip_host  # noqa: E402
from src.services.model_sizes import (  # noqa: E402
    ENTRIES, NOT_STATED, attach_sizes, find_size, parse_max_size, unrecorded_small_names, within_size,
)
from src.services.pricing_aggregator import PricingAggregatorService  # noqa: E402


def _pm(name, provider="Host", per_token=1e-07, quality=None):
    m = PricingMetrics(model_name=name, provider=provider, cost_per_input_token=per_token,
                       cost_per_output_token=per_token, context_window=128_000)
    m.quality_score = quality
    return m


def _catalogue():
    """The large model is the best value here, so only the size filter can keep it out."""
    models = [_pm("big-model", per_token=1e-08, quality=90), _pm("microsoft/phi-4", quality=65),
              _pm("meta-llama/Llama-3.2-1B-Instruct", quality=30), _pm("mistral/ministral-3b", quality=99)]
    attach_sizes(models)
    return models


def _service():
    svc = MagicMock()
    svc.get_all_pricing_async = AsyncMock(side_effect=lambda *a, **k: (_catalogue(), []))
    return svc


def _run(tool, **arguments):
    return asyncio.run(tool.execute(arguments))


class TestTable:
    @pytest.mark.parametrize("name,billions", [
        ("meta.llama3-1-8b-instruct-v1:0", 8.0), ("databricks-meta-llama-3-1-8b-instruct", 8.0),
        ("meta-llama/Meta-Llama-3.1-8B-Instruct-Turbo", 8.0), ("@cf/meta/llama-3.2-3b-instruct", 3.2),
        ("qwen/qwen3-8b-fp8", 8.2), ("allenai/olmOCR-7B-0725-FP8", 8.3), ("microsoft/Phi-4", 14.7),
        ("google/gemma-4-E4B-it", 8.0),  # the name says 4
        ("databricks-gemma-3-12b", 12.2), ("mistralai/Mistral-Nemo-Instruct-2407", 12.2),
    ])
    def test_host_names_find_the_size(self, name, billions):
        assert find_size(name).billions == billions

    @pytest.mark.parametrize("name", [
        "claude-haiku-5-5", "gpt-4o-mini", "gemini-3.5-flash-lite",  # makers don't publish these sizes
        "meta-llama/Llama-3.1-70B-Instruct", "openai/gpt-oss-20b", "microsoft/phi-4-mini",
        "meta-llama/Llama-4-Scout-17B-16E-Instruct", "deepseek/deepseek-r1-0528", "mistralai/Mixtral-8x7B-Instruct-v0.1",
        "mistral/ministral-3b", "Gryphe/MythoMax-L2-13b", "mistral-large-latest", "qwen3-8b-math",
    ])
    def test_other_models_are_not_given_a_size(self, name):
        assert find_size(name) is None

    def test_every_entry_is_small_sourced_and_named_once(self):
        names = [n for e in ENTRIES for n in e.models]
        assert len(names) == len(set(names))
        for e in ENTRIES:
            assert 0 < e.billions <= SMALL_MAX_BILLION and e.source.startswith("https://")
            for name in e.models:
                assert name == strip_host(name), f"{name} would never match"
                assert find_size(name) is e

    def test_hand_kept_lists_have_no_small_model_without_a_size(self):
        names = [n for s in PricingAggregatorService()._services() for n in (getattr(s, "STATIC_PRICING", None) or {})]
        assert len(names) > 100
        assert unrecorded_small_names(names) == []

    def test_unrecorded_names_skip_the_large_the_known_and_the_unsized(self):
        names = ["host/New-7B-Chat", "New-70B", "Mix-17B-128E", "mystery-mini", "microsoft/phi-4", *NOT_STATED]
        assert unrecorded_small_names(names) == ["new-7b-chat"]


class TestLimit:
    @pytest.mark.parametrize("value,expected", [(None, None), ("", None), (15, 15.0), ("8", 8.0), (0.5, 0.5)])
    def test_accepted(self, value, expected):
        assert parse_max_size(value) == expected

    @pytest.mark.parametrize("value", [0, -1, 15.1, 70, "nan", "inf", "small"])
    def test_refused(self, value):
        with pytest.raises(ValueError):
            parse_max_size(value)

    def test_an_unrecorded_size_never_fits(self):
        big, phi, llama, _ = _catalogue()
        assert not within_size(big, 15)
        assert within_size(phi, 15) and not within_size(phi, 14)
        assert within_size(llama, 2)


class TestTools:
    def test_short_price_list_keeps_small_models_and_names_their_size(self):
        result = _run(GetAllPricingTool(_service()), max_size_billion=15)
        assert result["total_models"] == 2
        assert result["billion_parameters"] == {"microsoft/phi-4": 14.7, "meta-llama/Llama-3.2-1B-Instruct": 1.2}
        assert "does not mean" in result["size_note"]

    def test_short_price_list_is_unchanged_without_the_filter(self):
        result = _run(GetAllPricingTool(_service()))
        assert result["total_models"] == 4
        assert "billion_parameters" not in result and "size_note" not in result

    def test_full_price_list_carries_the_size(self):
        rows = {m["model_name"]: m for m in _run(GetAllPricingTool(_service()), detail="full")["models"]}
        assert rows["microsoft/phi-4"]["size"]["is_small"] is True
        assert "size" not in rows["big-model"]

    @pytest.mark.parametrize("value", [30, 0, "tiny"])
    def test_a_wrong_limit_is_explained(self, value):
        for tool, extra in ((GetAllPricingTool, {}), (RecommendModelTool, {"description": "sort emails"})):
            result = _run(tool(_service()), max_size_billion=value, **extra)
            assert result["success"] is False and result["error"]

    def test_recommendation_stays_within_the_limit(self):
        with patch("src.services.router.enrich_models", AsyncMock(side_effect=lambda models: models)):
            tool = RecommendModelTool(_service())
            free = _run(tool, description="Summarize support tickets")
            small = _run(tool, description="Summarize support tickets", max_size_billion=15)
            tiny = _run(tool, description="Summarize support tickets", max_size_billion=2)
            none = _run(tool, description="Summarize support tickets", max_size_billion=0.5)
        assert free["recommended"]["model_name"] == "big-model"
        assert small["recommended"]["model_name"] == "microsoft/phi-4"
        assert small["recommended"]["size"]["billion_parameters"] == 14.7
        assert "14.7 billion parameters" in small["reason"]
        assert [a["model_name"] for a in small["alternatives"]] == ["meta-llama/Llama-3.2-1B-Instruct"]
        assert tiny["recommended"]["model_name"] == "meta-llama/Llama-3.2-1B-Instruct"
        assert none["success"] is False and "size" in none["error"]

    def test_performance_metrics_carry_the_size(self):
        rows = {m["model_name"]: m for m in _run(GetPerformanceMetricsTool(_service()))["models"]}
        assert rows["microsoft/phi-4"]["size"]["billion_parameters"] == 14.7
        assert "size" not in rows["big-model"]

    def test_both_tools_describe_the_limit(self):
        manager = ToolManager()
        for name in ("get_all_pricing", "recommend_model"):
            limit = manager.get_tool(name)["input_schema"]["properties"]["max_size_billion"]
            assert limit["maximum"] == SMALL_MAX_BILLION and limit["exclusiveMinimum"] == 0

    def test_the_chat_can_list_the_cheapest_small_models(self):
        raw = _run(GetAllPricingTool(_service()), detail="full")
        result = compact_pricing_result(raw, {"max_size_billion": 15})
        assert [r["billion_parameters"] for r in result["models"]] == [1.2, 14.7]
        assert result["total_models"] == 2 and result["size_note"]
        assert compact_pricing_result(raw, {})["total_models"] == 4
        assert compact_pricing_result(raw, {"max_size_billion": 99})["success"] is False
        schema = compact_pricing_schema(ToolManager().get_tool("get_all_pricing")["input_schema"])
        assert "max_size_billion" in schema["properties"]


class TestHttp:
    @pytest.fixture
    def client(self):
        with patch("src.main.get_pricing_aggregator", AsyncMock(return_value=_service())):
            yield TestClient(app)

    def test_pricing_filter(self, client):
        everything = client.get("/pricing").json()["models"]
        small = client.get("/pricing?max_size_billion=15").json()["models"]
        assert len(everything) == 4 and len(small) == 2
        assert all(m["size"]["is_small"] for m in small)
        assert all("size" not in m for m in everything if m["model_name"] in ("big-model", "mistral/ministral-3b"))

    @pytest.mark.parametrize("value", ["0", "16", "small"])
    def test_pricing_refuses_a_wrong_limit(self, client, value):
        assert client.get(f"/pricing?max_size_billion={value}").status_code == 422

    def test_performance_carries_the_size(self, client):
        rows = {m["model_name"]: m for m in client.get("/performance").json()["models"]}
        assert rows["microsoft/phi-4"]["size"]["source"].startswith("https://huggingface.co/microsoft/")
        assert "size" not in rows["big-model"]


def test_weekly_check_warns_about_a_new_small_model(tmp_path):
    (tmp_path / "host.json").write_text(json.dumps({"models": {"maker/New-7B": {}, "microsoft/phi-4": {}}}), encoding="utf-8")
    assert unrecorded_small_names(check._picked_up_names(str(tmp_path))) == ["new-7b"]
    result = {"date": "2026-12-27", "missing": {}, "warnings": {}, "stale_access": [], "unrecorded_sizes": ["new-7b"]}
    assert "size not recorded (warning only): new-7b" in check.render(result)
    assert "size not recorded" not in check.render({**result, "unrecorded_sizes": []})
