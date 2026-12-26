"""Daily spending limits for the pricing chat (v1.105.0): each caller's, everybody's, and what callers see."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from agent.conversation import ConversationStore  # noqa: E402
from agent.pricing_agent import PricingAgent  # noqa: E402
from agent.tools import build_agent_tools  # noqa: E402
from mcp.caller import ANONYMOUS  # noqa: E402
from mcp.tools.support_chat import client_address  # noqa: E402
from mcp.tools.tool_manager import ToolManager  # noqa: E402
from src.main import app  # noqa: E402
from src.services import chat_budget, support_budget  # noqa: E402
from src.services.chat_budget import CHAT_SPEND_WORKFLOW, HOLD_USD, ChatBudget, ChatLimitReached  # noqa: E402
from src.services.orchestrator_service import OrchestratorService  # noqa: E402
from src.services.orchestrator_store import OrchestratorStore  # noqa: E402
from tests.support_helpers import FakeBackend, FakeClock, run, say, settings  # noqa: E402

MILLION = 1_000_000


@pytest.fixture(autouse=True)
def limits(monkeypatch):
    """$1 a day for each caller, $2.50 for everybody. A question costs $1 per million input tokens."""
    monkeypatch.setattr(settings, "agent_daily_cap_per_caller_usd", 1.0)
    monkeypatch.setattr(settings, "agent_daily_cap_usd", 2.5)
    monkeypatch.setattr(chat_budget, "price_turn", AsyncMock(side_effect=lambda s, i, o: (i + o) / MILLION))


@pytest.fixture
def ledger(tmp_path):
    store = OrchestratorStore(str(tmp_path / "orch.db"))
    run(store.initialize())
    clock = FakeClock()
    service = OrchestratorService(store, clock=clock.now)
    with patch("src.services.orchestrator_service.get_orchestrator_service", return_value=service):
        yield SimpleNamespace(store=store, clock=clock)


async def spend(budget, address, usd):
    key = await budget.start(ANONYMOUS, address)
    return await budget.finish(key, {"input_tokens": int(usd * MILLION), "output_tokens": 0})


class TestLimits:
    def test_one_caller_stops_at_their_limit_and_others_go_on(self):
        budget = ChatBudget(settings)
        run(spend(budget, "1.1.1.1", 1.0))
        with pytest.raises(ChatLimitReached, match="starts again at .*T00:00:00Z"):
            run(budget.start(ANONYMOUS, "1.1.1.1"))
        run(spend(budget, "2.2.2.2", 0.5))

    def test_everybody_stops_at_the_total(self):
        budget = ChatBudget(settings)
        for address in ("1.1.1.1", "2.2.2.2", "3.3.3.3"):
            run(spend(budget, address, 0.9))
        with pytest.raises(ChatLimitReached):
            run(budget.start(ANONYMOUS, "4.4.4.4"))

    def test_a_new_day_starts_at_zero(self):
        clock = FakeClock()
        budget = ChatBudget(settings, clock=clock.now)
        run(spend(budget, "1.1.1.1", 2.5))
        clock.advance(86_400)
        run(spend(budget, "1.1.1.1", 0.1))

    def test_questions_sent_together_cannot_all_slip_through(self):
        async def burst(budget):
            return await asyncio.gather(*[budget.start(ANONYMOUS, "1.1.1.1") for _ in range(50)], return_exceptions=True)
        started = [r for r in run(burst(ChatBudget(settings))) if isinstance(r, str)]
        assert len(started) == pytest.approx(1.0 / HOLD_USD, abs=1)

    def test_holds_are_given_back(self):
        budget = ChatBudget(settings)
        for _ in range(100):
            run(spend(budget, "1.1.1.1", 0))
        assert not budget._held and run(budget.start(ANONYMOUS, "1.1.1.1"))

    def test_an_abandoned_question_still_costs_something(self):
        budget = ChatBudget(settings)
        key = run(budget.start(ANONYMOUS, "1.1.1.1"))
        assert run(budget.finish(key, {}, abandoned=True)) == HOLD_USD

    def test_the_local_server_has_only_the_total(self):
        budget = ChatBudget(settings)
        run(spend(budget, None, 2.0))
        run(spend(budget, None, 0.6))
        with pytest.raises(ChatLimitReached):
            run(budget.start(ANONYMOUS, None))


class TestLedger:
    def test_the_total_holds_across_processes_and_restarts(self, ledger):
        first, second = (ChatBudget(settings, clock=ledger.clock.now) for _ in range(2))
        for address in ("1.1.1.1", "2.2.2.2", "3.3.3.3"):
            run(spend(first, address, 0.9))
        with pytest.raises(ChatLimitReached):
            run(second.start(ANONYMOUS, "4.4.4.4"))
        assert run(ledger.store.spend_total(workflow_id=CHAT_SPEND_WORKFLOW)) == pytest.approx(2.7)
        ledger.clock.advance(86_400)
        run(second.start(ANONYMOUS, "4.4.4.4"))


def test_a_catalogue_price_of_zero_does_not_make_the_chat_free():
    free = SimpleNamespace(cost_per_input_token=0, cost_per_output_token=0)
    aggregator = SimpleNamespace(find_model_pricing=AsyncMock(return_value=free))
    with patch("src.services.pricing_aggregator.get_pricing_aggregator", AsyncMock(return_value=aggregator)):
        assert run(support_budget.price_turn(settings, MILLION, 0)) == settings.support_fallback_price_per_1m_in_usd


@pytest.fixture
def agent():
    """The real pricing agent with a scripted model: each question uses 600,000 tokens, so $0.60."""
    made = PricingAgent(tool_manager=ToolManager())
    made._tools = build_agent_tools(made._tool_manager, MagicMock())
    made._conversation_store, made._initialized = ConversationStore(), True
    made._llm_backend = FakeBackend([say("ok", tokens_in=500_000, tokens_out=100_000) for _ in range(10)])
    address = client_address.set("1.1.1.1")
    with patch("src.main.get_pricing_agent", AsyncMock(return_value=made)):
        yield made
    client_address.reset(address)


class TestAgent:
    def test_each_way_of_asking_counts_and_the_model_is_not_called_past_the_limit(self, agent):
        async def stream():
            return [e async for e in agent.chat_stream("hi")]
        run(agent.chat("hi"))
        assert any(e["type"] == "answer" for e in run(stream()))
        calls = len(agent._llm_backend.calls)
        for ask in (lambda: agent.chat("hi"), lambda: agent.run_task("hi"), stream):
            with pytest.raises(ChatLimitReached):
                run(ask())
        assert len(agent._llm_backend.calls) == calls == 2

    def test_a_question_that_times_out_is_counted(self, agent):
        async def slow(*args, **kwargs):
            await asyncio.sleep(30)
        agent._llm_backend.complete = slow
        budget = chat_budget.get_chat_budget(settings)

        async def ask():
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(agent.chat("hi"), timeout=0.05)
            await asyncio.sleep(0.05)
        run(ask())
        assert sum(budget._spent.values()) == HOLD_USD and not budget._held

    def test_the_website_and_the_api_say_so_in_plain_words(self, agent):
        client = TestClient(app)
        answers = [client.post("/agent/chat", json={"message": "hi"}) for _ in range(3)]
        assert [a.status_code for a in answers] == [200, 200, 429]
        assert "used today's allowance" in answers[-1].json()["detail"]
        streamed = client.post("/agent/chat/stream", json={"message": "hi"}).text
        assert '"type": "error"' in streamed and "used today's allowance" in streamed
