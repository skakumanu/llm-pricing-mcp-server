"""The same words get the same model and effort level from npx, the API, the assistant tools and the chat (v1.120.0)."""
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

import src.main as main_module  # noqa: E402
from agent.conversation import ConversationStore  # noqa: E402
from agent.pick_answer import asks_only_for_a_pick, with_shared_answer  # noqa: E402
from agent.pricing_agent import PricingAgent  # noqa: E402
from agent.tools import build_agent_tools  # noqa: E402
from mcp.tools.recommend_model import RecommendModelTool  # noqa: E402
from src.models.pricing import PricingMetrics, TaskCostLevel, TaskCosts  # noqa: E402
from src.services import pick as rule  # noqa: E402
from src.services.log_privacy import AccessLogFilter  # noqa: E402
from src.services.model_names import newest_of  # noqa: E402
from src.services.pick_words import KINDS, LEVELS, TOPICS, read_words  # noqa: E402
from src.services.recommendation_cache import RecommendationCache  # noqa: E402
from src.services.router import ModelRouter  # noqa: E402
from tests.support_helpers import FakeBackend, run, say  # noqa: E402

NPM = project_root / "npm" / "llm-pricing-mcp" / "bin"
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")

# Words, how they are read, and the model and effort level that every way of asking must name
QUESTIONS = [
    ("fix a python bug", "coding", "coder", "low"),
    ("refactor my React app", "coding", "coder", "low"),
    ("write a sales email", "general", "cheap", None),
    ("deep research", "general", "top", None),
    ("review a contract", "general", "top", None),
    ("plan a birthday party", "general", "cheap", None),
    ("gardening", "unclear", "cheap", None),
    ("write a python tutorial", "unclear", "cheap", None),
    ("a chair in blender", "3d", None, None),
    ("make a video", "media", None, None),
]


def _model(name, price_in, price_out, quality=None):
    return PricingMetrics(model_name=name, provider="Maker", cost_per_input_token=price_in / 1e6,
                          cost_per_output_token=price_out / 1e6, quality_score=quality)


def _catalogue():
    test = {"test": "Code test", "measures": "coding tasks", "cost_basis": "x", "score_meaning": "x", "credit": "Lab",
            "url": "https://example.com/test", "published_on": "2026-12-01"}
    coder = _model("coder", 3, 15, 82)
    coder.task_costs = [TaskCosts(**test, levels=[TaskCostLevel(effort="low", cost_usd=1.0, score=50),
                                                  TaskCostLevel(effort="max", cost_usd=4.0, score=52)])]
    # Described as made for something else, which must not keep it out of a coding answer
    coder.use_cases = ["Creative writing"]
    return [_model("cheap", 0.1, 0.5, 80), coder, _model("top", 4, 20, 87), _model("weak", 0.01, 0.01, 40),
            _model("unscored", 0.001, 0.001)]


@pytest.fixture
def aggregator():
    return MagicMock(get_all_pricing_async=AsyncMock(return_value=(_catalogue(), [])))


@pytest.fixture(autouse=True)
def scores_as_given():
    """Keep the made-up quality scores: the real ones belong to real models."""
    with patch("src.services.router.enrich_models", AsyncMock(side_effect=lambda models: models)):
        yield


@pytest.fixture
def client(aggregator):
    with patch.object(main_module, "get_router", return_value=ModelRouter(aggregator)), \
            patch.object(main_module, "get_pricing_aggregator", AsyncMock(return_value=aggregator)), \
            patch.object(main_module, "enrich_models", AsyncMock(side_effect=lambda models: models)), \
            patch.object(main_module, "get_savings_tracker", return_value=MagicMock(record_routing=AsyncMock())), \
            patch.object(main_module, "_router_recommend_cache", RecommendationCache()), \
            patch.object(main_module.settings, "rate_limit_per_minute", 0):
        yield TestClient(main_module.app)


@pytest.fixture
def assistant_tool(aggregator):
    return RecommendModelTool(aggregator)


@pytest.fixture
def chat(assistant_tool):
    """The website chat with a language model that fails the test when it is called."""
    async def execute(name, args):
        return await assistant_tool.execute(args)

    tools = MagicMock(execute_tool=execute)
    tools.get_tool = lambda name: {"input_schema": {}} if name == "recommend_model" else None
    agent = PricingAgent(tool_manager=tools)
    agent._tools = build_agent_tools(tools, MagicMock())
    agent._conversation_store, agent._initialized = ConversationStore(), True
    agent._llm_backend = FakeBackend([])
    return agent


@pytest.fixture
def npx(client):
    """The npm command against the real endpoint."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            reply = client.get(self.path)
            self.send_response(reply.status_code)
            self.end_headers()
            self.wfile.write(reply.content)

        def log_message(self, *args):
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()

    def ask(words):
        env = {**os.environ, "LLM_PRICING_MCP_URL": f"http://127.0.0.1:{server.server_port}/mcp"}
        out = subprocess.run(["node", str(NPM / "llm-pricing-mcp.js"), "pick", *words.split(), "--json"], env=env,
                             capture_output=True, text=True, encoding="utf-8", timeout=20, stdin=subprocess.DEVNULL)
        return json.loads(out.stdout)[0]

    yield ask
    server.shutdown()
    server.server_close()


def _named(pick):
    return (pick["model"], pick.get("effort")) if pick else (None, None)


@pytest.mark.parametrize("words,kind,model,effort", QUESTIONS)
def test_the_api_the_tool_and_the_chat_agree(client, assistant_tool, chat, words, kind, model, effort):
    api = client.get("/pick", params={"task": words}).json()
    assert api["read_as"] == kind and _named(api["pick"]) == (model, effort)
    posted = client.post("/pick", json={"task": words}).json()
    routed = client.post("/router/recommend", json={"description": words}).json()
    tool = run(assistant_tool.execute({"description": words}))
    proxied = client.post("/v1/chat/completions", json={
        "model": "any", "messages": [{"role": "system", "content": "code"}, {"role": "user", "content": words}]}).json()
    talked = run(chat.chat(f"Which model should I use for this: {words}")) if kind != "unclear" else run(
        chat.chat(f"Which model should I use to {words}?"))

    for found in (posted, routed, tool, proxied["routing_metadata"]):
        assert _named(found.get("pick")) == (model, effort)
    texts = {api["answer"], posted["answer"], routed["answer"], tool["answer"], talked.reply,
             proxied["choices"][0]["message"]["content"]}
    assert len(texts) == 1
    if model:  # older fields name the same model
        assert routed["recommended"]["model_name"] == tool["recommended"]["model_name"] == proxied["model"] == model


@needs_node
@pytest.mark.parametrize("words,kind,model,effort", QUESTIONS)
def test_the_npm_command_agrees(npx, client, words, kind, model, effort):
    got = npx(words)
    api = client.get("/pick", params={"task": words}).json()
    assert got["read_as"] == kind and _named(got["pick"]) == (model, effort)
    assert {k: v for k, v in got.items() if k not in ("asked", "read_as")} == api["results"][0]


def test_the_npm_package_ships_the_servers_words():
    ours = (project_root / "src" / "services" / "pick_words.json").read_bytes()
    assert (NPM / "words.json").read_bytes() == ours
    assert "words.json" in (NPM.parent / "package.json").read_text(encoding="utf-8")


@needs_node
def test_the_npm_package_reads_every_phrase_the_same_way():
    lists = json.loads((project_root / "src" / "services" / "pick_words.json").read_text(encoding="utf-8"))
    every = sorted({w for entry in lists["lists"].values() for w in " ".join(entry["words"]).split()})
    phrases = [w for w, *_ in QUESTIONS] + every + [f"write a {w}" for w in every] + [f"{w} script" for w in every] + [
        f"make {a} {b}" for a, b in zip(every, every[7:])] + [
        "Dress code for a wedding", "zip code lookup in python", "FIX two small BUGS.", "node.js... and c++!", "unit tests",
        "3d blog post", "under $5", "for 2 dollars", "max-cost 1", "up to", "ein Gedicht über Äpfel", "日本語 の email",
        "a\x07b\u200bc email", "snake_case api", "general advice on python", "coding a snake game", "²³ math", "e-mail"]
    script = """
      const { readWords } = require(process.argv[1]);
      const lines = JSON.parse(require('fs').readFileSync(0, 'utf8'));
      const first = (w) => ['coding', 'general'].find((k) => w[0].toLowerCase() === k);
      process.stdout.write(JSON.stringify(lines.map((l) => {
        const w = l.split(/\\s+/).filter(Boolean);
        const r = readWords(w, first(w));
        return [r.asked, r.clear ? r.kind : 'unclear', r.level || null, r.topic || null, r.because, r.limit];
      })))"""
    out = subprocess.run(["node", "-e", script, str(NPM / "words.js")], input=json.dumps(phrases), capture_output=True,
                         text=True, encoding="utf-8", timeout=30, check=True)
    alone = {"coding", "general", "3d"}  # one kind alone is answered before any words are read
    for phrase, theirs in zip(phrases, json.loads(out.stdout)):
        if phrase in alone:
            continue
        r = read_words(phrase)
        assert [r.asked, r.kind, r.level, r.topic, list(r.because), r.has_limit] == theirs, phrase
        assert r.kind in KINDS and r.level in (None, *LEVELS) and r.topic in (None, *TOPICS)


def test_at_the_same_price_the_makers_own_listing_is_named():
    def listed(name, provider, price_in, price_out):
        return _model(name, price_in, price_out, 87.3).model_copy(update={"provider": provider})
    models = [listed("system.ai.claude-opus-5-6", "Databricks", 4.00001, 19.99998), listed("claude-opus-5-6", "Anthropic", 4, 20)]
    for words in ("deep research", "write a sales email"):
        assert rule.answer(models, read_words(words)).pick.provider == "Anthropic"
    assert rule.answer([*models, listed("host/claude-opus-5-6", "Host", 3, 15)], read_words("deep research")).pick.provider == "Host"


def test_newest_keeps_one_version_of_each_family():
    names = ["claude-opus-5-5", "claude-opus-5-6", "claude-opus-4-20250514", "claude-haiku-5", "host/claude-opus-6", "gpt-9"]
    kept = newest_of([_model(name, 1, 1) for name in names], ["claude-opus", "Claude-Haiku ", "claude-sonnet"])
    assert [m.model_name for m in kept] == ["claude-opus-5-6", "claude-haiku-5"]


def test_every_topic_has_a_board():
    assert set(rule.BOARDS) == set(TOPICS)


def test_the_words_are_optional_and_mean_coding(client):
    assert _named(client.get("/pick").json()["pick"]) == ("coder", "low")
    assert _named(client.get("/pick", params={"kind": "general", "level": "demanding"}).json()["pick"]) == ("top", None)


def test_limits_apply_and_a_limit_in_words_is_mentioned(client):
    capped = client.get("/pick", params={"task": "write a sales email", "max_cost": 0.2}).json()
    assert capped["pick"]["model"] == "weak" and "the highest score for $0.20 or less" in capped["answer"]
    assert "A limit in plain words is not applied." in client.get("/pick", params={"task": "an email under $1"}).json()["answer"]
    nothing = client.get("/pick", params={"max_cost": 0.01}).json()
    assert nothing["pick"] is None and "Nothing fits those limits." in nothing["answer"]


def test_a_coding_tool_only_gets_models_it_can_run(client):
    with patch("src.services.client_models.is_runnable", side_effect=lambda entry, m: m.model_name in ("weak", "cheap")):
        got = client.get("/pick", params={"task": "deep research", "client": "Claude Code"}).json()
    assert got["pick"]["model"] == "cheap" and "among the models that fit your request" in got["answer"]
    assert client.get("/pick", params={"client": "no such tool"}).status_code == 422
    assert client.post("/pick", json={"client": "no such tool"}).status_code == 422


def test_a_filter_that_leaves_no_tested_model_says_so(client):
    body = {"description": "fix a python bug", "max_cost_per_1m_tokens": 1}
    got = client.post("/router/recommend", json=body).json()
    assert got["recommended"]["model_name"] == got["pick"]["model"] == "cheap" and "effort" not in got["pick"]
    assert "The coding test here has no result for these models." in got["answer"]


def test_only_unscored_models_are_said_to_be_unscored(aggregator):
    aggregator.get_all_pricing_async.return_value = ([_model("plain", 1, 1)], [])
    got = run(RecommendModelTool(aggregator).execute({"description": "write a sales email"}))
    assert got["pick"] is None and "plain" in got["answer"] and "no match has a quality score" in got["answer"]


def test_a_named_task_type_wins_over_the_words(assistant_tool):
    coding = run(assistant_tool.execute({"description": "help my team", "task_type": "code_generation"}))
    other = run(assistant_tool.execute({"description": "a python script", "task_type": "translation"}))
    assert coding["pick"]["effort"] == "low" and "effort" not in other["pick"]


def test_words_asked_in_an_address_stay_out_of_the_log():
    record = logging.LogRecord("uvicorn.access", logging.INFO, "x", 1, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5", "GET", "/pick?task=secret+plan", "1.1", 200), None)
    AccessLogFilter().filter(record)
    assert record.getMessage() == '- - "GET /pick HTTP/1.1" 200'


@pytest.mark.parametrize("message", [
    "Which model should I use for deep research, and why?", "What's the best model for legal contracts?", "fix a python bug",
    "write a sales email", "for 3d", "I want to translate a menu", "Help me debug my api", "best LLM for customer support?"])
def test_plain_questions_need_no_ai_model(message):
    expected = message != "for 3d"  # names no task, so it stays with the AI model
    assert asks_only_for_a_pick(message, first_turn=True) is expected


@pytest.mark.parametrize("message", [
    "Which is the cheapest model for coding?", "best model for coding under $1", "Which Claude model is best for research?",
    "Compare GPT and Claude for legal work", "What does claude-opus-5-6 cost?", "Which of them is best for email?",
    "set up a price alert", "create a budget alert for my team", "How do I use your api?", "write to my boss about the price",
    "fix my boiler", "Hello", "", "delete my conversation", "best small model for email", "x" * 400,
    "best model to run on my own server for chat"])
def test_anything_more_goes_to_the_ai_model(message):
    assert not asks_only_for_a_pick(message, first_turn=True)


def test_later_in_a_conversation_a_bare_task_is_a_follow_up():
    assert not asks_only_for_a_pick("write a short email", first_turn=False)
    assert asks_only_for_a_pick("And which model should I use for email?", first_turn=False)


def test_the_chat_streams_and_stores_the_same_answer(chat, client):
    async def events():
        return [e async for e in chat.chat_stream("fix a python bug")]
    streamed = run(events())
    expected = client.get("/pick", params={"task": "fix a python bug"}).json()["answer"]
    final = [e for e in streamed if e["type"] == "answer"][0]
    assert final["text"] == expected == "".join(e["text"] for e in streamed if e["type"] == "token")
    assert final["usage"] == {"input_tokens": 0, "output_tokens": 0}
    _, history = run(chat._conversation_store.get_or_create(final["conversation_id"]))
    assert [t["content"] for t in history.to_messages()] == ["fix a python bug", expected]


def test_an_ai_reply_that_names_another_model_gets_the_shared_answer():
    call = {"tool": "recommend_model", "result": {"success": True, "answer": "Start with claude-opus-5-6.",
                                                  "pick": {"model": "claude-opus-5-6"}}}
    assert with_shared_answer("Use GPT-6.2 Sol.", [call]).endswith("answer this with:\nStart with claude-opus-5-6.")
    for reply, calls in (("Use Claude Opus 5.6.", [call]), ("Use Sol.", [call, call]), ("Use Sol.", []), ("", [call])):
        assert with_shared_answer(reply, calls) == reply


def test_the_ai_model_is_told_to_start_with_the_shared_answer(chat):
    from agent.react_loop import SYSTEM_PROMPT
    assert re.search(r"Start your reply with its `answer`, word for word", SYSTEM_PROMPT)
    chat._llm_backend = FakeBackend([say("It costs $4.")])
    assert run(chat.chat("Which is the cheapest model for coding?")).reply.startswith("It costs $4.")
