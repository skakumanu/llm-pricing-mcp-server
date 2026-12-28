"""Every MCP tool has a title and a label, and the labels are true (mcp/tools/tool_labels.py).

Claude lets a read-only tool run without asking each time, so a wrong label would let a tool
change something unnoticed. The tests below run the tools on real temporary databases.
"""
import asyncio
import hashlib
import sqlite3
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import src.main as main
from agent import conversation
from agent.tools import build_agent_tools
from mcp.caller import CUSTOMER_ONLY, KIND_CUSTOMER, OPERATOR_ONLY, ORG_SCOPED, McpCaller
from mcp.server import MCPServer
from mcp.tools.tool_labels import ADDS, ASK_FIRST, READS, TOOL_LABELS
from mcp.tools.tool_manager import SHORT_LIST_TOOLS, ToolManager
from src.services import budget_alerts, pricing_alerts, pricing_history, usage_tracker
from src.services.pricing_aggregator import PricingAggregatorService

ORG = "org-labels"
CUSTOMER = McpCaller(kind=KIND_CUSTOMER, customer_id="cust-labels", org_id=ORG, tier="free")
HOOK = "https://hooks.example/labels"
MODEL = "claude-haiku-5-5"
SESSION = "session-labels"
CHAT = "chat-labels"

# Arguments for every read-only tool; {} where it needs none.
READ_ARGUMENTS = {
    "recommend_model": {"description": "fix a python bug"},
    "compare_costs": {"model_names": [MODEL], "input_tokens": 1000, "output_tokens": 100},
    "estimate_cost": {"model_name": MODEL, "input_tokens": 1000, "output_tokens": 100},
    "predict_cost": {"prompt": "Summarize this page"},
    "optimize_workload": {"workloads": [{"task_type": "chat", "monthly_requests": 1000}]},
    "get_all_pricing": {}, "get_pricing_trends": {}, "get_ide_pricing": {}, "get_performance_metrics": {},
    "get_use_cases": {}, "get_pricing_history": {}, "get_pricing_export_url": {}, "check_price_drift": {},
    "get_data_quality": {}, "get_usage_summary": {}, "analyze_session_usage": {"session_id": SESSION},
    "list_budget_alerts": {}, "get_telemetry": {}, "get_cache_stats": {}, "list_price_alerts": {},
    "list_conversations": {},
}


def _with(label):
    return {name for name, (_, hints) in TOOL_LABELS.items() if hints == label}


# ── The list an assistant gets ──────────────────────────────────────────────

def _http_tools(path):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    return TestClient(main.app).post(path, json=body).json()["result"]["tools"]


def _local_tools():
    request = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    return asyncio.run(MCPServer()._handle_request(request))["result"]["tools"]


@pytest.mark.parametrize("tools", [
    lambda: _http_tools("/mcp"), lambda: _http_tools("/mcp?tools=short"), _local_tools,
], ids=["full", "short", "local"])
def test_every_listed_tool_has_a_title_and_both_labels(tools):
    for tool in tools():
        notes = tool["annotations"]
        assert tool["title"] and tool["title"] == notes["title"], tool["name"]
        assert isinstance(notes["readOnlyHint"], bool) and isinstance(notes["destructiveHint"], bool)
        assert not (notes["readOnlyHint"] and notes["destructiveHint"]), tool["name"]
        assert len(tool["name"]) <= 64  # the directory's limit


def test_the_labels_cover_exactly_the_tools():
    assert set(TOOL_LABELS) == set(ToolManager().tools)
    titles = [title for title, _ in TOOL_LABELS.values()]
    assert len(set(titles)) == len(titles)
    assert max(map(len, titles)) <= 40


def test_every_short_list_tool_is_read_only():
    assert set(SHORT_LIST_TOOLS) <= _with(READS)


# ── The labels are true ─────────────────────────────────────────────────────

@pytest.fixture(scope="module")
def tm():
    """One set of tools with one price list, so the prices are gathered once."""
    return ToolManager(aggregator=PricingAggregatorService())


@pytest.fixture
def stored(tmp_path, monkeypatch, tm):
    """One temporary database with something of every kind in it, behind the real services."""
    path = str(tmp_path / "labels.db")
    services = {
        "history": pricing_history.PricingHistoryService(path),
        "alerts": pricing_alerts.PricingAlertService(path),
        "usage": usage_tracker.UsageTrackerService(path),
        "budgets": budget_alerts.BudgetAlertService(path),
        "chats": conversation.SQLiteConversationStore(path),
    }
    monkeypatch.setattr(pricing_history, "_history_service", services["history"])
    monkeypatch.setattr(pricing_alerts, "_alert_service", services["alerts"])
    monkeypatch.setattr(usage_tracker, "_usage_tracker", services["usage"])
    monkeypatch.setattr(budget_alerts, "_budget_alert_service", services["budgets"])
    monkeypatch.setattr(conversation, "_conversation_store", services["chats"])

    async def fill():
        for service in services.values():
            await service.initialize()
        await services["history"].record_snapshot([SimpleNamespace(
            model_name=MODEL, provider="Anthropic", cost_per_input_token=1e-7, cost_per_output_token=5e-7)])
        alert = await services["alerts"].register(url=HOOK, threshold_pct=5.0)
        budget = await services["budgets"].register(url=HOOK, threshold_usd=1000.0, org_id=ORG)
        await services["usage"].record_event(
            provider="Anthropic", model_name=MODEL, input_tokens=1000, output_tokens=100, cost_usd=0.01,
            org_id=ORG, session_id=SESSION)
        _, chat = await services["chats"].get_or_create(CHAT)
        chat.add("user", "hello")
        await services["chats"].save(CHAT, chat)
        return alert, budget

    alert, budget = asyncio.run(fill())

    def contents():
        with sqlite3.connect(path) as db:
            return hashlib.sha256("\n".join(db.iterdump()).encode()).hexdigest()

    def run(name, arguments):
        access = tm.caller_access(name)
        caller = {ORG_SCOPED: CUSTOMER, CUSTOMER_ONLY: CUSTOMER, OPERATOR_ONLY: McpCaller.operator()}.get(access)
        return asyncio.run(tm.execute_tool(name, arguments, **({"caller": caller} if caller else {})))

    return {"contents": contents, "run": run, "alert": alert, "budget": budget}


def test_every_read_only_tool_has_a_call_below():
    assert set(READ_ARGUMENTS) == _with(READS)


@pytest.mark.parametrize("name", sorted(READ_ARGUMENTS))
def test_a_read_only_tool_leaves_the_databases_as_they_were(stored, name):
    before = stored["contents"]()
    result = stored["run"](name, READ_ARGUMENTS[name])
    assert result["success"] is True, result
    assert stored["contents"]() == before


ADD_ARGUMENTS = {
    "register_price_alert": {"url": HOOK},
    "register_budget_alert": {"url": HOOK, "threshold_usd": 50},
    "record_usage": {"model_name": MODEL, "input_tokens": 10, "output_tokens": 5},
    "import_session_usage": {"session_id": "another", "entries": [
        {"model_name": MODEL, "input_tokens": 10, "output_tokens": 5}]},
}


@pytest.mark.parametrize("name", sorted(ADD_ARGUMENTS))
def test_an_adding_tool_does_store_something(stored, name):
    assert TOOL_LABELS[name][1] == ADDS
    before = stored["contents"]()
    assert stored["run"](name, ADD_ARGUMENTS[name])["success"] is True
    assert stored["contents"]() != before


@pytest.mark.parametrize("name,arguments", [
    ("delete_price_alert", lambda s: {"alert_id": s["alert"]["id"]}),
    ("manage_price_alert", lambda s: {"action": "delete", "alert_token": s["alert"]["alert_token"]}),
    ("delete_budget_alert", lambda s: {"alert_id": s["budget"]["id"]}),
    ("delete_conversation", lambda s: {"conversation_id": CHAT}),
])
def test_a_deleting_tool_is_marked_ask_first(stored, name, arguments):
    assert TOOL_LABELS[name][1] == ASK_FIRST
    assert stored["run"](name, arguments(stored))["deleted"] is True


def test_the_other_writing_tools_are_labelled_by_what_they_can_reach():
    """These need a model provider, so they are checked by what they hold, not by running them."""
    rest = set(TOOL_LABELS) - _with(READS) - set(ADD_ARGUMENTS) - {
        "delete_price_alert", "manage_price_alert", "delete_budget_alert", "delete_conversation"}
    assert rest == {"dispatch", "ask_agent", "support_chat"}
    assert TOOL_LABELS["dispatch"][1] == ASK_FIRST  # spends the caller's money
    reach = {tool.name for tool in build_agent_tools(ToolManager(), rag_pipeline=None)}
    assert "manage_price_alert" in reach and TOOL_LABELS["ask_agent"][1] == ASK_FIRST
    assert TOOL_LABELS["support_chat"][1] == ADDS
