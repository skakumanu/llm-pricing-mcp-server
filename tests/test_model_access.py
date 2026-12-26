"""Who can use a model, and what its maker blocks (src/services/model_access.py, v1.95.0)."""
import asyncio
import re
import sys
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))
sys.path.insert(0, str(project_root / "scripts"))

import check_newest_models as check  # noqa: E402
from mcp.tools.get_all_pricing import GetAllPricingTool  # noqa: E402
from mcp.tools.get_performance_metrics import GetPerformanceMetricsTool  # noqa: E402
from mcp.tools.optimize_workload import OptimizeWorkloadTool  # noqa: E402
from mcp.tools.predict_cost import PredictCostTool  # noqa: E402
from mcp.tools.recommend_model import RecommendModelTool  # noqa: E402
from src.models.dispatch import DispatchPolicy  # noqa: E402
from src.models.pricing import ACCESS_STALE_AFTER_DAYS, ModelAccess, PricingMetrics  # noqa: E402
from src.services.base_provider import BasePricingProvider  # noqa: E402
from src.services.dispatch_service import DispatchService  # noqa: E402
from src.services.model_access import ENTRIES, attach_access, find_entry, is_restricted, stale_entries  # noqa: E402
from src.services.pricing_aggregator import PricingAggregatorService  # noqa: E402
from src.services.router import ModelRouter, RouterConstraints  # noqa: E402

MYTHOS = "claude-mythos-5-2"


def _pm(name, provider="Anthropic", per_token=5e-06, quality=None):
    m = PricingMetrics(model_name=name, provider=provider, cost_per_input_token=per_token,
                       cost_per_output_token=per_token, context_window=200_000)
    m.quality_score = quality
    return m


def _catalogue():
    """Mythos wins on quality and, here, on price too, so only the access rule can keep it out."""
    models = [_pm(MYTHOS, per_token=1e-07, quality=96), _pm("claude-opus-5-6", quality=92),
              _pm("model-x", "Other", quality=80)]
    attach_access(models)
    return models


def _service():
    svc = MagicMock()
    svc.get_all_pricing_async = AsyncMock(side_effect=lambda *a, **k: (_catalogue(), []))
    return svc


class TestTable:
    @pytest.mark.parametrize("name", [
        "claude-mythos-5", "claude-mythos-5-1", "claude-mythos-5-2", "anthropic/claude-mythos-5-2",
        "claude-mythos-6",  # not entered yet, still never recommended
        "gpt-6.2-cyber", "gpt-7-cyber",
    ])
    def test_restricted(self, name):
        assert find_entry(name).status == "restricted"

    @pytest.mark.parametrize("name", [
        "claude-opus-5-6", "claude-fable-5-2", "databricks-claude-fable-5-2", "system.ai.claude-sonnet-5-6",
    ])
    def test_open_with_blocked_topics(self, name):
        entry = find_entry(name)
        assert entry.status == "open" and entry.blocked_topics

    @pytest.mark.parametrize("name", ["gpt-6", "claude-opus-4-8", "gemini-helium", "mythomax-l2-13b"])
    def test_unrecorded_models_say_nothing(self, name):
        m = _pm(name)
        attach_access([m])
        assert m.access is None and not is_restricted(m)
        assert "access" not in m.model_dump()

    def test_every_entry_cites_a_dated_https_source(self):
        for e in ENTRIES:
            assert e.source.startswith("https://") and e.note and e.models
            assert date.fromisoformat(e.as_of) <= datetime.now(UTC).date()

    def test_no_model_is_entered_twice(self):
        names = [n for e in ENTRIES for n in e.models]
        assert len(names) == len(set(names))


class TestStaleness:
    def test_flagged_only_after_90_days(self):
        first = min(date.fromisoformat(e.as_of) for e in ENTRIES)
        assert stale_entries(first + timedelta(days=ACCESS_STALE_AFTER_DAYS)) == []
        assert stale_entries(first + timedelta(days=ACCESS_STALE_AFTER_DAYS + 1))

    @pytest.mark.parametrize("age,expected", [(0, False), (ACCESS_STALE_AFTER_DAYS + 1, True)])
    def test_is_stale_is_reported(self, age, expected):
        as_of = (datetime.now(UTC).date() - timedelta(days=age)).isoformat()
        access = ModelAccess(status="open", note="n", source="https://example.com", as_of=as_of)
        assert access.model_dump()["is_stale"] is expected

    def test_weekly_check_warns_without_failing(self):
        def result(day):
            return check.run(snapshot_only=True, date=day, required=[], reported=[], services=[])
        fresh = result(max(e.as_of for e in ENTRIES))
        assert fresh["stale_access"] == [] and "Who can use" not in check.render(fresh)
        old = result("2099-01-01")
        assert len(old["stale_access"]) == len(ENTRIES)
        assert f"Who can use claude-mythos-5, claude-mythos-5-1, {MYTHOS}" in check.render(old)
        assert old["missing"] == {}


class TestLiveFilter:
    """The live list holds what our own account can use, so Mythos is missing from it."""

    def _filter(self, names, live):
        class _P(BasePricingProvider):
            async def fetch_pricing_data(self):
                return []
        return [m.model_name for m in _P("Anthropic")._apply_live_filter([_pm(n) for n in names], live)]

    def test_restricted_stays_and_retired_goes(self):
        assert self._filter([MYTHOS, "claude-opus-5-6", "claude-opus-3"], ["claude-opus-5-6"]) == \
            ["claude-opus-5-6", MYTHOS]

    def test_no_match_still_falls_back_to_the_full_list(self):
        assert self._filter([MYTHOS, "claude-opus-3"], ["something-else"]) == [MYTHOS, "claude-opus-3"]


class TestRouter:
    def _pick(self, **kw):
        return asyncio.run(ModelRouter(_service()).get_optimal_model(RouterConstraints(**kw)))

    @pytest.mark.parametrize("kw", [{}, {"min_quality_score": 90}, {"preferred_provider": "Anthropic"}])
    def test_never_a_default_pick(self, kw):
        result = self._pick(**kw)
        assert result.recommended.model_name != MYTHOS
        assert MYTHOS not in [m.model_name for m in result.alternatives]

    def test_offered_when_asked_and_the_reason_says_so(self):
        result = self._pick(include_restricted=True)
        assert result.recommended.model_name == MYTHOS
        assert "Only organizations approved" in result.reason

    def test_naming_one_counts_as_asking(self):
        router, mythos = ModelRouter(_service()), _catalogue()[0]
        assert router.hard_filter_reason(mythos, RouterConstraints()) == "restricted_access"
        assert router.hard_filter_reason(mythos, RouterConstraints(named_models=(MYTHOS,))) is None


class TestDispatchPolicy:
    @pytest.mark.parametrize("policy,allowed", [
        ({}, False),
        ({"include_restricted": True}, True),
        ({"objective": "pinned", "pinned_model": MYTHOS}, True),
        ({"allow": [MYTHOS]}, True),
        ({"allow": ["claude-opus-5-6"]}, False),
        ({"allow": ["Anthropic"]}, False),  # naming the provider is not naming the model
    ])
    def test_restricted_model_eligibility(self, policy, allowed):
        service = DispatchService.__new__(DispatchService)
        constraints = service._build_constraints(DispatchPolicy(**policy), None)
        reason = ModelRouter(_service()).hard_filter_reason(_catalogue()[0], constraints)
        assert reason == (None if allowed else "restricted_access")


class TestTools:
    @pytest.mark.parametrize("tool,args", [
        (RecommendModelTool, {"description": "Summarize a report"}),
        (PredictCostTool, {"prompt": "Summarize this"}),
        (OptimizeWorkloadTool, {"workloads": [{
            "name": "w", "task_type": "summarization", "monthly_requests": 100, "avg_input_tokens": 1000, "avg_output_tokens": 1000}]}),
    ])
    def test_picks_skip_restricted_unless_asked(self, tool, args):
        def run(extra):
            result = asyncio.run(tool(_service()).execute({**args, **extra}))
            assert result["success"], result
            return str(result)
        assert MYTHOS not in run({})
        assert MYTHOS in run({"include_restricted": True})

    def test_listings_show_access(self):
        perf = asyncio.run(GetPerformanceMetricsTool(_service()).execute({}))
        row = next(m for m in perf["models"] if m["model_name"] == MYTHOS)
        assert row["access"]["status"] == "restricted"
        assert MYTHOS not in str(perf["best_value"])
        listed = asyncio.run(GetAllPricingTool(_service()).execute({"detail": "full"}))
        assert "restricted" in str(next(m for m in listed["models"] if m["model_name"] == MYTHOS))


def test_real_catalogue_labels_mythos_and_never_picks_it():
    with patch.object(BasePricingProvider, "_fetch_live_model_ids", new=AsyncMock(return_value=None)):
        models, _ = asyncio.run(PricingAggregatorService().get_all_pricing_async())
    restricted = {m.model_name for m in models if is_restricted(m)}
    assert {"claude-mythos-5", "claude-mythos-5-1", MYTHOS} <= restricted
    svc = MagicMock(get_all_pricing_async=AsyncMock(return_value=(models, [])))
    for floor in (None, 75, 80, 85):
        result = asyncio.run(ModelRouter(svc).get_optimal_model(RouterConstraints(min_quality_score=floor)))
        picks = [m for m in [result.recommended, *result.alternatives] if m is not None]
        assert not [m.model_name for m in picks if is_restricted(m)]


def test_compare_page_shows_who_can_use_a_model():
    page = (project_root / "static" / "compare" / "index.html").read_text(encoding="utf-8")
    assert "Approved organizations only" in page
    assert re.search(r"\$\{renderAccessSection\(perf\.access\)\}", page)
