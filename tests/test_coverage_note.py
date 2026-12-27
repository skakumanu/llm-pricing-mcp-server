"""The pricing chat says when no test covers the work it was asked about (v1.112.0)."""
import json
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from agent.conversation import ConversationStore  # noqa: E402
from agent.coverage_note import NO_TEST_NOTE, no_test_covers, with_coverage_note  # noqa: E402
from agent.pricing_agent import PricingAgent  # noqa: E402
from agent.tools import build_agent_tools  # noqa: E402
from mcp.tools.tool_manager import ToolManager  # noqa: E402
from tests.support_helpers import FakeBackend, run, say  # noqa: E402

PICK = "I recommend GPT-6.2 Sol."
# The word "price" keeps it with the AI model: a plain question gets the shared answer (test_pick_same_everywhere.py)
RESEARCH = "Which model should I use for deep research, and at what price?"
RECOMMENDED = [{"tool": "recommend_model"}]


@pytest.mark.parametrize("question", [
    RESEARCH, "Best model for RAG pipelines?", "what should I use to write a novel?", "best model for 3D", "and for legal work?",
    "what about medical coding?", "What's the best model for my customer emails under $1?", "which llm for support tickets"])
def test_work_without_a_test_gets_the_sentence(question):
    assert with_coverage_note(question, PICK, []) == f"{PICK}\n\n{NO_TEST_NOTE}"


@pytest.mark.parametrize("question", [
    "best model for python", "which model for coding?", "best model in Cursor", "Which model should I use to build a website?",
    "which model for unit tests?", "best model for data analysis in SQL"])
def test_work_that_may_be_coding_never_gets_it(question):
    assert with_coverage_note(question, PICK, RECOMMENDED) == PICK


@pytest.mark.parametrize("question", [
    "What's the cheapest model?", "Compare GPT-4o vs Claude", "Cost for 1M tokens on Anthropic?",
    "What is the best model for under $5 per 1M tokens?", "Which provider is cheapest for Llama 4?",
    "best model with function calling", "What is the best model with a large context window?"])
def test_questions_about_prices_and_abilities_stay_as_they_are(question):
    assert with_coverage_note(question, PICK, []) == with_coverage_note(question, PICK, RECOMMENDED) == PICK


def test_a_recommendation_counts_without_the_usual_question_words():
    asked = "pull something together that summarizes contracts"
    assert no_test_covers(asked, PICK, RECOMMENDED) and not no_test_covers(asked, PICK, [])


def test_it_is_not_added_twice_or_to_an_answer_without_a_model():
    once = with_coverage_note(RESEARCH, PICK, [])
    assert with_coverage_note(RESEARCH, once, []) == once
    refusal = "I can only help with model prices."
    assert with_coverage_note("best recipe for dinner?", refusal, []) == refusal and with_coverage_note(RESEARCH, "", []) == ""


def test_the_sentence_is_still_true():
    """A published test for other work would make the sentence false for it: change the note then."""
    tests = json.loads((project_root / "data" / "task_costs.json").read_text(encoding="utf-8"))["tests"]
    assert tests and all("coding" in t["measures"] for t in tests)


@pytest.fixture
def agent():
    made = PricingAgent(tool_manager=ToolManager())
    made._tools = build_agent_tools(made._tool_manager, MagicMock())
    made._conversation_store, made._initialized = ConversationStore(), True
    made._llm_backend = FakeBackend([say(PICK) for _ in range(3)])
    return made


def test_every_way_of_asking_adds_it(agent):
    async def events():
        return [e async for e in agent.chat_stream(RESEARCH)]
    expected = f"{PICK}\n\n{NO_TEST_NOTE}"
    first = run(agent.chat(RESEARCH))
    assert first.reply == expected and run(agent.run_task(RESEARCH)).reply == expected
    streamed = run(events())
    assert [e["text"] for e in streamed if e["type"] == "answer"] == [expected]
    assert "".join(e["text"] for e in streamed if e["type"] == "token").endswith(NO_TEST_NOTE)
    _, history = run(agent._conversation_store.get_or_create(first.conversation_id))
    assert history.to_messages()[-1]["content"] == expected


def test_a_coding_answer_is_left_alone(agent):
    assert run(agent.chat("best model for python, and its price?")).reply == PICK
