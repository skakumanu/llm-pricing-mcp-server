"""The server, not the AI model, works out what a chat question costs a day, a month or a year (v1.122.0)."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from agent.conversation import ConversationStore  # noqa: E402
from agent.cost_over_time import CHECK_IT, DO_THE_SUM, SERVER_SUM, ask_again, with_server_sum  # noqa: E402
from agent.pricing_agent import PricingAgent  # noqa: E402
from agent.react_loop import _sanitize_tool_args  # noqa: E402
from agent.tools import build_agent_tools  # noqa: E402
from mcp.tools.tool_manager import ToolManager  # noqa: E402
from src.models.pricing import PricingMetrics  # noqa: E402
from src.services.cost_calculator import RequestSize, PERIODS, cost_over_time, usd  # noqa: E402
from tests.support_helpers import FakeBackend, run, say, tool  # noqa: E402

EMAILS = "I need to sort 10,000 support emails a day into folders. Which model should I use, and roughly what would it cost a month?"
# What the live chat said on Dec 27, 2026: the cost of one day, called the cost of a month
WRONG = "Start with claude-haiku-5-5. For 10,000 support emails a day your estimated monthly cost would be around $0.30."
ONE_EMAIL = {"model_name": "claude-haiku-5-5", "input_tokens": 100, "output_tokens": 0, "requests": 10_000, "per": "day"}


def _model(name, dollars_in, dollars_out):
    return PricingMetrics(model_name=name, provider="Anthropic", cost_per_input_token=dollars_in / 1e6,
                          cost_per_output_token=dollars_out / 1e6, pricing_model="per_token")


HAIKU, OPUS = _model("claude-haiku-5-5", 0.10, 0.50), _model("claude-opus-5-6", 4, 20)


@pytest.fixture
def manager():
    made = ToolManager()
    service = MagicMock()
    service.find_model_offers = AsyncMock(side_effect=lambda name: [m for m in (HAIKU, OPUS) if m.model_name == name])
    service.get_all_pricing_async = AsyncMock(return_value=([OPUS, HAIKU], []))
    for name in ("estimate_cost", "compare_costs"):
        made.tools[name]["instance"].service = service
    return made


@pytest.fixture
def ask(manager):
    """Asks the chat, with the AI model's turns written out. Gives the reply and what the model was sent."""
    def _ask(question, *turns, how="chat"):
        agent = PricingAgent(tool_manager=manager)
        agent._tools = build_agent_tools(manager, MagicMock())
        agent._conversation_store, agent._initialized = ConversationStore(), True
        agent._llm_backend = FakeBackend(list(turns))
        if how == "stream":
            async def events():
                return [e async for e in agent.chat_stream(question)]
            got = run(events())
            text = [e["text"] for e in got if e["type"] == "answer"]
            assert len(text) == 1 and text[0].endswith("".join(e["text"] for e in got if e["type"] == "token"))
            return text[0], agent._llm_backend
        return run(getattr(agent, how)(question)).reply, agent._llm_backend
    return _ask


# --- the sum ---

@pytest.mark.parametrize("per, day, month, year", [
    ("hour", 24, 720, 8760), ("day", 1, 30, 365), ("week", 1 / 7, 30 / 7, 365 / 7), ("month", 1 / 30, 1, 12), ("year", 1 / 365, 1 / 12, 1)])
def test_every_period(per, day, month, year):
    row = cost_over_time([("m", "p", 0.5)], 10, per, RequestSize(1, 1))["over_time"]["costs"][0]
    assert (row["per_day"], row["per_month"], row["per_year"]) == pytest.approx((5 * day, 5 * month, 5 * year), abs=1e-6)
    assert per in PERIODS


def test_the_tools_do_the_sum(manager):
    # 10,000 emails x 100 tokens = 1M tokens a day, at $0.10 per 1M
    one = run(manager.tools["estimate_cost"]["instance"].execute(ONE_EMAIL))
    assert one["total_cost"] == 0.00001, "the cost of one request stays what it was"
    assert one["answer"] == ("For 10,000 requests a day, 100 tokens in and 0 out each:\n"
                             "claude-haiku-5-5 from Anthropic: $0.10 a day, $3.00 a month, $36.50 a year")
    both = run(manager.tools["compare_costs"]["instance"].execute({
        "model_names": ["claude-opus-5-6", "claude-haiku-5-5"], "input_tokens": 1000, "output_tokens": 100, "requests": 50, "per": "hour"}))
    assert [(c["model_name"], c["per_month"]) for c in both["over_time"]["costs"]] == [("claude-haiku-5-5", 5.4), ("claude-opus-5-6", 216.0)]


def test_without_a_volume_the_tools_answer_as_before(manager):
    args = {k: v for k, v in ONE_EMAIL.items() if k not in ("requests", "per")}
    assert not {"over_time", "answer"} & set(run(manager.tools["estimate_cost"]["instance"].execute(args)))


@pytest.mark.parametrize("wrong", [{"requests": 0}, {"requests": -1}, {"requests": "10"}, {"per": "fortnight"}, {"per": None}, {"requests": None}])
def test_a_volume_that_makes_no_sense_is_refused(manager, wrong):
    result = run(manager.tools["estimate_cost"]["instance"].execute({**ONE_EMAIL, **wrong}))
    assert result["success"] is False and ("requests" in result["error"])


@pytest.mark.parametrize("amount, text", [(30660, "$30,660.00"), (9, "$9.00"), (0.15, "$0.15"), (0.0999, "$0.10"), (0.0045, "$0.0045"), (0, "$0.00")])
def test_dollars(amount, text):
    assert usd(amount) == text


# --- token counts reach the tools whole ---

def test_big_amounts_are_not_cut():
    """Two million tokens were priced as ten thousand: the live chat said $0.24 for what costs $28."""
    amounts = {"input_tokens": 2_000_000, "output_tokens": 1_000_000, "requests": 50_000, "min_context_window": 200_000,
               "min_context_tokens": 200_000, "estimated_monthly_requests": 300_000}
    assert _sanitize_tool_args(amounts) == amounts
    assert _sanitize_tool_args({"input_tokens": 10**30, "limit": 10**30, "top_k": 10**30}) == {
        "input_tokens": 10**12, "limit": 10_000, "top_k": 10_000}


def test_a_big_job_gets_the_right_price(ask):
    reply, model = ask("What do 2 million input tokens and 1 million output tokens cost on claude-opus-5-6?",
                       tool("estimate_cost", {"model_name": "claude-opus-5-6", "input_tokens": 2_000_000, "output_tokens": 1_000_000}),
                       say("$28.00"))
    assert reply == "$28.00" and '"total_cost": 28.0' in str(model.calls[-1])


# --- the chat ---

@pytest.mark.parametrize("how", ["chat", "stream", "run_task"])
def test_the_ai_model_has_to_let_the_server_do_the_sum(ask, how):
    right = "Start with claude-haiku-5-5. It costs about $3 a month for 100 tokens an email."
    reply, model = ask(EMAILS, say(WRONG), tool("estimate_cost", ONE_EMAIL), say(right), how=how)
    assert reply.startswith(right) and "$0.30" not in reply and SERVER_SUM not in reply and CHECK_IT not in reply
    assert DO_THE_SUM in str(model.calls[1])


@pytest.mark.parametrize("how", ["chat", "stream", "run_task"])
def test_a_wrong_sum_never_stands_alone(ask, how):
    reply, _ = ask(EMAILS, tool("estimate_cost", ONE_EMAIL), say(WRONG), how=how)
    assert f"{SERVER_SUM}\nFor 10,000 requests a day" in reply and "$3.00 a month" in reply
    # It is asked once, not again and again
    stubborn, model = ask(EMAILS, say(WRONG), say(WRONG), how=how)
    assert CHECK_IT in stubborn and len(model.calls) == 2


@pytest.mark.parametrize("question", [
    EMAILS, "How much is 1M tokens a day on Opus?", "cost of 500 requests/hour, 2,000 tokens each?", "2k calls per week, how expensive is that?",
    "What do I pay for 20,000 summaries daily?", "Which model for 300 contracts each month under $50?"])
def test_questions_with_an_amount_of_work(question):
    assert ask_again(question, "About $5.", []) == DO_THE_SUM


@pytest.mark.parametrize("question", [
    "What's the cheapest model?", "Compare GPT-4o vs Claude", "Cost for 1M tokens on Anthropic?", "What does Copilot cost a month?",
    "Is Cursor worth $20 a month?", "What does claude-opus-5-6 cost a month?", "What does Opus 5.6 cost per month?",
    "How did prices change over the last 30 days?", "Which model for 10,000 emails a day?"])
def test_other_questions_are_left_alone(question):
    assert ask_again(question, "About $5.", []) is None and with_server_sum(question, "About $5.", []) == "About $5."


def test_a_question_back_is_left_alone():
    assert ask_again(EMAILS, "How long is one email?", []) is None


@pytest.mark.parametrize("reply, stands", [
    ("claude-haiku-5-5: $3 a month", True), ("claude-haiku-5-5: about $3.00 a month, $36.50 a year", True),
    ("claude-haiku-5-5: $0.10 a day", False), ("claude-haiku-5-5: $30 a month", False), ("It is $3 a month", False)])
def test_the_figure_asked_about_must_be_there(reply, stands):
    calls = [{"tool": "estimate_cost", "result": cost_over_time([("claude-haiku-5-5", "Anthropic", 0.00001)], 10_000, "day", RequestSize(100, 0))}]
    assert (with_server_sum(EMAILS, reply, calls) == reply) is stands
    yearly = with_server_sum("10,000 emails a day, what is that a year?", "claude-haiku-5-5: $3 a month", calls)
    assert "$36.50 a year" in yearly
