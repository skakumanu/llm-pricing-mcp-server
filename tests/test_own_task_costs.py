"""Cost per finished task from recorded usage (v1.99.0). All figures here are invented."""
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from mcp.caller import McpCaller  # noqa: E402
from mcp.tools.get_usage_summary import GetUsageSummaryTool  # noqa: E402
from mcp.tools.import_session_usage import ImportSessionUsageTool  # noqa: E402
from mcp.tools.record_usage import RecordUsageTool  # noqa: E402
from mcp.tools.tool_manager import ToolManager  # noqa: E402
from src.models.pricing import UsageEventRequest, UsageSummaryResponse  # noqa: E402
from src.services.cost_calculator import compute_usage_cost  # noqa: E402
from src.services.task_costs import EFFORT_LEVELS  # noqa: E402
from src.services.usage_tracker import UsageTrackerService  # noqa: E402

PRICE = SimpleNamespace(model_name="model-a", provider="Maker", cost_per_input_token=10e-6,
                        cost_per_output_token=50e-6, cost_per_cached_input_token=1e-6)


@pytest_asyncio.fixture
async def svc(tmp_path):
    s = UsageTrackerService(str(tmp_path / "usage.db"))
    await s.initialize()
    return s


async def _call(svc, session, cost, model="model-a", org="org-a", tokens=100, **kw):
    await svc.record_event(provider="Maker", model_name=model, input_tokens=tokens, output_tokens=tokens,
                           cost_usd=cost, org_id=org, session_id=session, **kw)


async def _tasks(svc, org="org-a", days=30):
    return (await svc.get_summary(org_id=org, days=days))["tasks"]


class TestCostPerFinishedTask:
    @pytest.mark.asyncio
    async def test_unfinished_tasks_make_the_finished_ones_dearer(self, svc):
        await _call(svc, "s1", 1.0, effort="high")
        await _call(svc, "s1", 2.0, effort="high", task_finished=True)
        await _call(svc, "s2", 3.0, effort="high", task_finished=False)
        tasks = await _tasks(svc)
        assert (tasks["finished"], tasks["unfinished"], tasks["not_marked"]) == (1, 1, 0)
        assert tasks["by_model"] == [{
            "models": ["model-a"], "effort": "high", "finished_tasks": 1, "unfinished_tasks": 1,
            "total_cost_usd": 6.0, "has_estimated_usage": False, "cost_per_finished_task_usd": 6.0,
        }]

    @pytest.mark.asyncio
    async def test_unmarked_sessions_are_counted_but_never_costed(self, svc):
        await _call(svc, "s1", 5.0)
        await _call(svc, None, 7.0)
        tasks = await _tasks(svc)
        assert tasks == {"finished": 0, "unfinished": 0, "not_marked": 1, "by_model": []}

    @pytest.mark.asyncio
    async def test_no_price_when_nothing_finished(self, svc):
        await _call(svc, "s1", 5.0, task_finished=False)
        (row,) = (await _tasks(svc))["by_model"]
        assert row["cost_per_finished_task_usd"] is None and row["total_cost_usd"] == 5.0

    @pytest.mark.asyncio
    async def test_levels_and_model_mixes_are_kept_apart(self, svc):
        await _call(svc, "s1", 4.0, effort="max", task_finished=True)
        await _call(svc, "s2", 1.0, effort="low", task_finished=True)
        await _call(svc, "s3", 1.0, effort="low")
        await _call(svc, "s3", 1.0, model="model-b", effort="high", task_finished=True)
        rows = [(r["models"], r["effort"], r["cost_per_finished_task_usd"]) for r in (await _tasks(svc))["by_model"]]
        assert rows == [(["model-a"], "low", 1.0), (["model-a", "model-b"], "mixed", 2.0), (["model-a"], "max", 4.0)]

    @pytest.mark.asyncio
    async def test_a_task_can_be_marked_later_and_the_last_mark_wins(self, svc):
        await _call(svc, "s1", 2.0, effort="low", task_finished=True)
        await _call(svc, "s1", 0.0, model="other", tokens=0, task_finished=False, occurred_at=time.time() - 60)
        (row,) = (await _tasks(svc))["by_model"]
        assert (row["models"], row["finished_tasks"], row["unfinished_tasks"]) == (["model-a"], 0, 1)

    @pytest.mark.asyncio
    async def test_a_task_that_began_before_the_window_keeps_its_whole_cost(self, svc):
        old = time.time() - 10 * 86400
        await _call(svc, "s1", 9.0, occurred_at=old)
        await _call(svc, "s1", 1.0, task_finished=True)
        await _call(svc, "s2", 50.0, occurred_at=old, task_finished=True)
        (row,) = (await _tasks(svc, days=7))["by_model"]
        assert (row["finished_tasks"], row["cost_per_finished_task_usd"]) == (1, 10.0)

    @pytest.mark.asyncio
    async def test_estimated_calls_are_flagged(self, svc):
        await _call(svc, "s1", 1.0, is_estimated=True)
        await _call(svc, "s1", 1.0, task_finished=True)
        assert (await _tasks(svc))["by_model"][0]["has_estimated_usage"] is True


class TestPrivacy:
    @pytest.mark.asyncio
    async def test_an_org_never_sees_another_orgs_tasks(self, svc):
        await _call(svc, "same-id", 1.0, task_finished=True)
        await _call(svc, "same-id", 99.0, org="org-b", task_finished=False)
        (row,) = (await _tasks(svc))["by_model"]
        assert (row["finished_tasks"], row["unfinished_tasks"], row["total_cost_usd"]) == (1, 0, 1.0)

    @pytest.mark.asyncio
    async def test_the_tool_refuses_a_caller_without_a_key(self, svc):
        with patch("mcp.tools.get_usage_summary.get_usage_tracker", return_value=svc):
            result = await GetUsageSummaryTool().execute({}, caller=McpCaller.anonymous())
        assert result["error_code"] == "customer_key_required" and "tasks" not in result

    @pytest.mark.asyncio
    async def test_export_and_deletion_cover_the_new_fields(self, svc):
        await _call(svc, "s1", 1.0, effort="low", task_finished=True, cached_input_tokens=40)
        (event,) = await svc.list_events("org-a")
        assert (event["effort"], event["task_finished"], event["cached_input_tokens"]) == ("low", 1, 40)
        assert await svc.delete_org("org-a") == 1
        assert (await _tasks(svc))["finished"] == 0


class TestRecording:
    def test_reused_input_costs_the_models_own_lower_price(self):
        assert compute_usage_cost(PRICE, 1000, 100) == pytest.approx(0.015)
        assert compute_usage_cost(PRICE, 1000, 100, 900) == pytest.approx(0.0069)
        unknown = SimpleNamespace(**{**vars(PRICE), "cost_per_cached_input_token": None})
        assert compute_usage_cost(unknown, 1000, 100, 900) == pytest.approx(0.015)

    @pytest.fixture
    def aggregator(self):
        return MagicMock(find_model_pricing=AsyncMock(return_value=PRICE))

    @pytest.mark.asyncio
    async def test_record_usage_tool_end_to_end(self, svc, aggregator):
        tool = RecordUsageTool(aggregator=aggregator)
        args = {"model_name": "model-a", "input_tokens": 1000, "output_tokens": 100, "cached_input_tokens": 900,
                "org_id": "org-a", "session_id": "s1", "effort": "medium", "task_finished": True}
        with patch("mcp.tools.record_usage.get_usage_tracker", return_value=svc):
            result = await tool.execute(args)
        assert result["success"] is True and result["task_finished"] is True
        (row,) = (await _tasks(svc))["by_model"]
        assert (row["effort"], row["cost_per_finished_task_usd"]) == ("medium", 0.0069)

    @pytest.mark.asyncio
    async def test_import_marks_the_whole_session(self, svc, aggregator):
        entry = {"model_name": "model-a", "input_tokens": 1000, "output_tokens": 100}
        args = {"org_id": "org-a", "session_id": "s1", "effort": "low", "task_finished": True,
                "entries": [entry, {**entry, "cached_input_tokens": 900}, {**entry, "cached_input_tokens": 1001}]}
        with patch("mcp.tools.import_session_usage.get_usage_tracker", return_value=svc):
            result = await ImportSessionUsageTool(aggregator=aggregator).execute(args)
        assert result["summary"]["recorded_exact"] == 2 and result["summary"]["failed"] == 1
        (row,) = (await _tasks(svc))["by_model"]
        assert (row["finished_tasks"], row["effort"]) == (1, "low")
        assert row["cost_per_finished_task_usd"] == pytest.approx(0.0219)

    @pytest.mark.asyncio
    @pytest.mark.parametrize("bad", [
        {"effort": "extreme"}, {"task_finished": "yes"}, {"task_finished": True, "session_id": None},
        {"cached_input_tokens": 11}, {"cached_input_tokens": -1}, {"cached_input_tokens": True},
    ])
    async def test_bad_fields_record_nothing(self, svc, aggregator, bad):
        args = {"model_name": "model-a", "input_tokens": 10, "output_tokens": 1, "session_id": "s1",
                "org_id": "org-a", **bad}
        with patch("mcp.tools.record_usage.get_usage_tracker", return_value=svc):
            result = await RecordUsageTool(aggregator=aggregator).execute(args)
        assert result["success"] is False
        assert await svc.list_events("org-a") == []

    @pytest.mark.parametrize("bad", [
        {"cached_input_tokens": 11}, {"task_finished": True}, {"effort": "extreme", "session_id": "s1"},
    ])
    def test_the_web_request_has_the_same_rules(self, bad):
        with pytest.raises(ValueError):
            UsageEventRequest(model_name="model-a", input_tokens=10, output_tokens=1, **bad)

    def test_the_tool_schemas_offer_the_same_levels(self):
        tools = ToolManager().tools
        for name in ("record_usage", "import_session_usage"):
            properties = tools[name]["input_schema"]["properties"]
            assert tuple(properties["effort"]["enum"]) == EFFORT_LEVELS
            assert properties["task_finished"]["type"] == "boolean"


@pytest.mark.asyncio
async def test_an_existing_database_gains_the_columns_and_keeps_its_rows(tmp_path):
    path = str(tmp_path / "old.db")
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE usage_events (id INTEGER PRIMARY KEY AUTOINCREMENT, org_id TEXT, "
                   "recorded_at REAL NOT NULL, occurred_at REAL NOT NULL, provider TEXT NOT NULL, "
                   "model_name TEXT NOT NULL, input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL, "
                   "cost_usd REAL NOT NULL, request_id TEXT, session_id TEXT)")
        db.execute("INSERT INTO usage_events (org_id, recorded_at, occurred_at, provider, model_name, input_tokens, "
                   "output_tokens, cost_usd, session_id) VALUES ('org-a', ?, ?, 'Maker', 'model-a', 5, 5, 2.0, 's1')",
                   (time.time(), time.time()))
    svc = UsageTrackerService(path)
    await svc.initialize()
    await svc.initialize()
    assert (await _tasks(svc))["not_marked"] == 1
    await _call(svc, "s1", 0.0, tokens=0, task_finished=True)
    assert (await _tasks(svc))["by_model"][0]["cost_per_finished_task_usd"] == 2.0


@pytest.mark.asyncio
async def test_the_summary_fits_the_web_response(svc):
    await _call(svc, "s1", 1.0, task_finished=True)
    response = UsageSummaryResponse(**await svc.get_summary(org_id="org-a", days=30))
    assert response.tasks.by_model[0].cost_per_finished_task_usd == 1.0
