"""Price alerts and pricing chats linked to an account (v1.99.5): the stores, the chat and the MCP tools.

The HTTP side is in test_account_export_delete.py.
"""
import asyncio
import sqlite3
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))

from agent.conversation import ConversationStore, SQLiteConversationStore  # noqa: E402
from agent.pricing_agent import PricingAgent  # noqa: E402
from agent.tools import build_agent_tools  # noqa: E402
from mcp.caller import ANONYMOUS, KIND_CUSTOMER, McpCaller  # noqa: E402
from mcp.tools.ask_agent import AskAgentTool  # noqa: E402
from mcp.tools.register_price_alert import RegisterPriceAlertTool  # noqa: E402
from mcp.tools.tool_manager import ToolManager  # noqa: E402
from src.services.pricing_alerts import PricingAlertService  # noqa: E402
from tests.support_helpers import FakeBackend, say, tool  # noqa: E402

ANN = McpCaller(kind=KIND_CUSTOMER, customer_id="c1", org_id="orgA", tier="free")
BEN = McpCaller(kind=KIND_CUSTOMER, customer_id="c2", org_id="orgB", tier="free")
OPERATOR = McpCaller.operator()
URL = "https://example.com/hook"


def run(coro):
    return asyncio.run(coro)


@pytest.fixture
def alerts(tmp_path):
    service = PricingAlertService(str(tmp_path / "prices.db"))
    run(service.initialize())
    with patch("mcp.tools.register_price_alert.get_pricing_alert_service", return_value=service):
        yield service


@pytest.fixture(params=["memory", "sqlite"])
def env(request, tmp_path, alerts):
    if request.param == "memory":
        store = ConversationStore()
    else:
        store = SQLiteConversationStore(str(tmp_path / "conversations.db"))
        run(store.initialize())
    agent = PricingAgent(tool_manager=ToolManager())
    agent._tools = build_agent_tools(agent._tool_manager, MagicMock())
    agent._conversation_store, agent._llm_backend, agent._initialized = store, FakeBackend([]), True
    return SimpleNamespace(store=store, agent=agent, backend=agent._llm_backend, alerts=alerts)


class TestAlertStore:
    def test_listed_and_erased_per_organisation(self, alerts):
        for org in ("orgA", "orgA", "orgB", None):
            record = run(alerts.register(URL, 5.0, org_id=org))
            assert "org_id" not in record
        mine = run(alerts.list_for_org("orgA"))
        assert len(mine) == 2
        assert set(mine[0]) == {"id", "url", "threshold_pct", "provider", "model_name", "created_at"}
        assert run(alerts.delete_org("orgA")) == 2 and run(alerts.delete_org("orgA")) == 0
        assert len(run(alerts.list_alerts())) == 2

    def test_the_token_still_works_for_a_linked_alert(self, alerts):
        token = run(alerts.register(URL, 5.0, org_id="orgA"))["alert_token"]
        assert run(alerts.get_by_token(token))["url"] == URL
        assert run(alerts.delete_by_token(token)) is not None

    def test_an_older_table_gains_the_column_and_keeps_its_rows(self, tmp_path):
        path = str(tmp_path / "older.db")
        with sqlite3.connect(path) as db:
            db.execute("CREATE TABLE pricing_alerts (id INTEGER PRIMARY KEY AUTOINCREMENT, url TEXT NOT NULL, "
                       "threshold_pct REAL NOT NULL DEFAULT 5.0, provider TEXT, model_name TEXT, "
                       "created_at REAL NOT NULL, token_hash TEXT)")
            db.execute("INSERT INTO pricing_alerts (url, created_at) VALUES (?, 1.0)", (URL,))
        service = PricingAlertService(path)
        run(service.initialize())
        run(service.initialize())  # a second start changes nothing
        assert [a["url"] for a in run(service.list_alerts())] == [URL]
        assert run(service.list_for_org("orgA")) == []


class TestTools:
    @pytest.mark.parametrize("caller,linked", [(ANN, 1), (OPERATOR, 0), (ANONYMOUS, 0), (None, 0)])
    def test_an_alert_is_linked_only_to_a_customer(self, alerts, caller, linked):
        assert run(RegisterPriceAlertTool().execute({"url": URL}, caller=caller))["success"] is True
        assert len(run(alerts.list_for_org("orgA"))) == linked
        assert len(run(alerts.list_alerts())) == 1

    def test_the_organisation_cannot_be_named_in_the_arguments(self, alerts):
        run(ToolManager().execute_tool("register_price_alert", {"url": URL, "org_id": "orgB"}, caller=ANN))
        run(ToolManager().execute_tool("register_price_alert", {"url": URL, "org_id": "orgB"}))
        assert run(alerts.list_for_org("orgB")) == [] and len(run(alerts.list_for_org("orgA"))) == 1

    @pytest.mark.parametrize("autonomous", [True, False])
    def test_ask_agent_passes_a_customer_on(self, autonomous):
        agent = MagicMock()
        agent.chat = agent.run_task = AsyncMock(return_value=SimpleNamespace(
            reply="", conversation_id="x", tool_calls=[], sources=[]))
        for caller, expected in ((ANN, {"caller": ANN}), (ANONYMOUS, {}), (OPERATOR, {}), (None, {})):
            out = run(AskAgentTool(agent).execute({"message": "hi", "autonomous": autonomous}, caller=caller))
            assert out["success"] is True and agent.chat.await_args.kwargs == expected


async def _chat(agent, message, conversation_id=None, **who):
    return (await agent.chat(message, conversation_id, **who)).conversation_id


async def _stream(agent, message, conversation_id=None, **who):
    events = [e async for e in agent.chat_stream(message, conversation_id, **who)]
    return next(e["conversation_id"] for e in events if e["type"] == "answer")


WAYS = pytest.mark.parametrize("ask", [_chat, _stream], ids=["chat", "stream"])


class TestPricingChat:
    @WAYS
    def test_linked_to_the_customer_who_asked(self, env, ask):
        mine = run(ask(env.agent, "blue bicycle", caller=ANN))
        assert run(env.store.owner_of(mine)) == "orgA"
        assert run(ask(env.agent, "more", mine, caller=ANN)) == mine
        assert "blue bicycle" in str(env.backend.calls[-1]["messages"])
        for who in ({}, {"caller": BEN}, {"caller": OPERATOR}):
            assert run(ask(env.agent, "what did I say?", mine, **who)) != mine
            assert "blue bicycle" not in str(env.backend.calls[-1]["messages"])
        assert run(env.store.delete_for_org("orgA")) == 1
        assert len(run(env.store.get_or_create(mine))[1]) == 0

    @WAYS
    def test_a_chat_started_without_a_key_joins_the_account_when_the_key_is_sent(self, env, ask):
        cid = run(ask(env.agent, "first"))
        assert run(env.store.owner_of(cid)) is None
        assert run(ask(env.agent, "second", cid, caller=ANN)) == cid
        assert run(env.store.owner_of(cid)) == "orgA"

    @WAYS
    @pytest.mark.parametrize("who,linked", [({"caller": ANN}, 1), ({}, 0)], ids=["key", "no-key"])
    def test_an_alert_set_up_in_the_chat(self, env, ask, who, linked):
        env.backend.script = [tool("register_price_alert", {"url": URL}), say("done")]
        run(ask(env.agent, f"alert me at {URL}", **who))
        assert len(run(env.alerts.list_alerts())) == 1
        assert len(run(env.alerts.list_for_org("orgA"))) == linked

    def test_the_key_opens_no_account_data(self, env):
        env.backend.script = [tool("get_usage_summary", {"org_id": "orgA"}), say("done")]
        response = run(env.agent.chat("what did I spend?", caller=ANN))
        assert response.tool_calls[0]["result"]["error_code"] == "customer_key_required"

    def test_a_support_conversation_is_not_continued_here(self, env):
        async def seed():
            cid, history = await env.store.get_or_create("sup-1", org_id="orgA")
            history.add("user", "blue bicycle")
            await env.store.save(cid, history, org_id="orgA")
        run(seed())
        assert run(_chat(env.agent, "hi", "sup-1", caller=ANN)) != "sup-1"


def test_two_processes_see_the_same_conversation(tmp_path):
    path = str(tmp_path / "conversations.db")
    one, two = SQLiteConversationStore(path), SQLiteConversationStore(path)
    run(one.initialize())

    async def turn(store, text):
        cid, history = await store.get_or_create("shared", org_id="orgA")
        history.add("user", text)
        await store.save(cid, history, org_id="orgA")
        return len(history)

    assert [run(turn(one, "a")), run(turn(two, "b")), run(turn(one, "c"))] == [1, 2, 3]
    assert run(two.delete_for_org("orgA")) == 1
    assert len(run(one.get_or_create("shared"))[1]) == 0
