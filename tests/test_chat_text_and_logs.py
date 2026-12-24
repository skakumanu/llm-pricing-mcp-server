"""One rule for keys and passwords in chat text, and what the activity log holds (v1.99.3).

Secret-shaped strings are put together at runtime, so none lands in a commit.
"""
import asyncio
import json
import logging
import secrets
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from agent.conversation import ConversationStore, SQLiteConversationStore  # noqa: E402
from agent.pricing_agent import PricingAgent  # noqa: E402
from agent.tools import ADDRESS_WITH_SECRET, build_agent_tools  # noqa: E402
from mcp.tools.ask_agent import AskAgentTool  # noqa: E402
from src.services.log_privacy import AccessLogFilter, caller_tag, configure_log_privacy  # noqa: E402
from src.services.secret_text import REDACTED, redact_for_model, redact_for_storage, redact_secrets  # noqa: E402
from tests.support_helpers import FakeBackend, build_env, say, tool  # noqa: E402

BODY = "aB3dE5gH7jK9" * 4
HEX = "0123456789abcdef" * 2

KEYS = {
    "openai": "sk-" + "proj-" + BODY,
    "openrouter": "sk-" + "or-v1-" + HEX * 2,
    "stripe": "sk" + "_live_" + BODY[:24],
    "google": "AI" + "za" + BODY[:35],
    "groq": "gsk" + "_" + BODY,
    "hugging face": "hf" + "_" + BODY[:34],
    "xai": "xai" + "-" + BODY,
    "replicate": "r8" + "_" + BODY[:37],
    "nvidia": "nvapi" + "-" + BODY,
    "databricks": "da" + "pi" + HEX,
    "github": "gh" + "p_" + BODY[:36],
    "aws id": "AK" + "IA" + "ABCDEFGH23456789",
    "slack": "xo" + "xb-" + "123456789012-" + BODY[:24],
    "web token": "ey" + "J" + BODY[:20] + "." + BODY + "." + BODY[:30],
    "no prefix": BODY[:43],
    "hexadecimal": HEX,
    "grouped": "-".join([HEX[:8], HEX[:4], HEX[4:8], HEX[8:12], HEX[:12]]),
    "with slashes": "wJalr" + "XUtnFE/K7MDENG" + "+bPxRfiCYEXA" + "MPLE9KEY",
}
WORD, MIXED, SHORT = "tulips" + "42", "k3y" + "-of-" + "mine5", "1234" + "abcd" + "5678"
SAID = {  # text -> the part that must go
    f"my password is {WORD}": WORD,
    f"Password: {WORD}!": WORD,
    f"DB_PASSWORD='{WORD}'": WORD,
    "the pwd was tulip.": "tulip",
    f"api key = {MIXED}": MIXED,
    f"client_secret={MIXED}": MIXED,
    f"x-api-key: {SHORT}": SHORT,
    f"Authorization: Bearer {SHORT}ef": SHORT,
    f"token={SHORT}{SHORT}": SHORT,
    f"postgres://bob:{WORD}@db.example/x": WORD,
    "-----BEGIN RSA PRIVATE" + " KEY-----\nMIIabc\n-----END RSA PRIVATE" + " KEY-----": "MIIabc",
}
PLAIN = [
    "Which is cheaper for 1000 tokens, gpt-4o-mini or claude-haiku-4-5-20251001?",
    "cost_per_input_token = 0.0000025000000000001 and output token: $0.50",
    "is a password required? my password is not working",
    "is an api key free? what is the api key: optional",
    "Compare accounts/fireworks/models/llama-v3p1-405b-instruct-long and Meta-Llama-3.1-70B-Instruct-Turbo-Free",
    "the secret is caching prompts",
    "registry_key: deepinfra/meta-llama/Llama-3.3-70B-Instruct",
    "send it to https://example.com/hooks/prices",
    "# ----------------------------------------------------------- notes",
]


def run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------------- the rules

class TestRules:
    @pytest.mark.parametrize("key", KEYS.values(), ids=KEYS.keys())
    def test_keys_go(self, key):
        for change in (redact_for_model, redact_for_storage):
            out = change(f"why does {key} fail with gpt-4o?")
            assert key not in out and out == f"why does {REDACTED} fail with gpt-4o?"

    @pytest.mark.parametrize("text,secret", SAID.items())
    def test_named_secrets_go(self, text, secret):
        for change in (redact_secrets, redact_for_model, redact_for_storage):
            assert secret not in change(text) and REDACTED in change(text)

    @pytest.mark.parametrize("text", PLAIN)
    def test_ordinary_text_stays(self, text):
        assert redact_for_model(text) == text and redact_for_storage(text) == text

    def test_every_listed_model_name_stays_readable(self):
        names = set()
        for path in (project_root / "data" / "registry_models").glob("*.json"):
            for entry in _entries(json.loads(path.read_text(encoding="utf-8"))):
                names.add(entry)
        assert len(names) > 300
        assert [n for n in names if redact_for_model(n) != n] == []

    def test_random_keys_go(self):
        kept = [k for k in (secrets.token_urlsafe(32) for _ in range(2000)) if redact_for_model(k) == k]
        assert kept == []

    def test_doing_it_twice_changes_nothing(self):
        for text in [*SAID, *KEYS.values()]:
            once = redact_for_storage(text)
            assert redact_for_storage(once) == once

    def test_not_text(self):
        for change in (redact_secrets, redact_for_model, redact_for_storage):
            assert change(None) is None and change(42) == 42

    @pytest.mark.parametrize("piece", ["a_", "x-", "password ", "a://", "token_", "client_access_", "A", "key is "])
    def test_long_input_is_quick(self, piece):
        text = piece * (20_000 // len(piece))
        start = time.perf_counter()
        redact_for_model(text)
        redact_for_storage(text)
        assert time.perf_counter() - start < 2


def _entries(value):
    if isinstance(value, dict):
        for name in ("model_name", "registry_key"):
            if isinstance(value.get(name), str):
                yield value[name]
        for inner in value.values():
            yield from _entries(inner)
    elif isinstance(value, list):
        for inner in value:
            yield from _entries(inner)


# ---------------------------------------------------------------------------------- the pricing chat

@pytest.fixture(params=["memory", "sqlite"])
def env(request, tmp_path):
    if request.param == "memory":
        store = ConversationStore()
    else:
        store = SQLiteConversationStore(str(tmp_path / "conversations.db"))
        run(store.initialize())
    backend = FakeBackend([say("one"), say("two")])
    agent = PricingAgent(tool_manager=MagicMock())
    agent._conversation_store, agent._llm_backend, agent._initialized = store, backend, True
    return SimpleNamespace(store=store, backend=backend, agent=agent, path=tmp_path / "conversations.db")


async def _chat(agent, message, conversation_id=None):
    return (await agent.chat(message, conversation_id)).conversation_id


async def _stream(agent, message, conversation_id=None):
    events = [e async for e in agent.chat_stream(message, conversation_id)]
    return next(e["conversation_id"] for e in events if e["type"] == "answer")


async def _tool(agent, message, conversation_id=None):
    return (await AskAgentTool(agent).execute({"message": message, "conversation_id": conversation_id}))["conversation_id"]

WAYS = pytest.mark.parametrize("ask", [_chat, _stream, _tool], ids=["chat", "stream", "ask_agent"])
MESSAGE = f"My key {KEYS['openai']} and password: {WORD} fail. What does gpt-4o cost?"


def _kept(env, conversation_id):
    kept = run(env.store.get_or_create(conversation_id))[1].to_messages()
    if env.path.exists():
        assert KEYS["openai"].encode() not in env.path.read_bytes()
        assert WORD.encode() not in env.path.read_bytes()
    return kept


class TestPricingChat:
    @WAYS
    def test_not_read_by_the_model_and_not_kept(self, env, ask):
        cid = run(ask(env.agent, MESSAGE))
        run(ask(env.agent, "and gpt-4o-mini?", cid))
        for text in (str(env.backend.calls), str(_kept(env, cid))):
            assert KEYS["openai"] not in text and WORD not in text
            assert "What does gpt-4o cost?" in text

    def test_single_task_mode(self, env):
        run(env.agent.run_task(MESSAGE))
        assert KEYS["openai"] not in str(env.backend.calls) and WORD not in str(env.backend.calls)

    def test_the_model_is_told_what_the_mark_means(self, env):
        run(env.agent.chat("hello"))
        assert REDACTED in env.backend.calls[0]["system"]

    @WAYS
    def test_a_conversation_kept_earlier_follows_the_same_rules(self, env, ask):
        async def seed():
            cid, history = await env.store.get_or_create("older")
            history.add("user", MESSAGE)
            history.add("assistant", "It costs less.")
            await env.store.save(cid, history)
        run(seed())
        assert run(ask(env.agent, "and gpt-4o-mini?", "older")) == "older"
        assert KEYS["openai"] not in str(env.backend.calls)
        kept = _kept(env, "older") if not env.path.exists() else run(env.store.get_or_create("older"))[1].to_messages()
        assert KEYS["openai"] not in str(kept) and len(kept) == 4
        assert [m["role"] for m in kept] == ["user", "assistant", "user", "assistant"]

    def test_an_alert_address_reaches_the_model_whole_but_is_not_kept_whole(self, env):
        address = "https://hooks.example.com/services/T00000000/" + BODY[:24]
        cid = run(_chat(env.agent, f"alert me at {address}"))
        assert address in str(env.backend.calls)
        assert address not in str(_kept(env, cid))


class TestAlertTools:
    def _run(self, name, url):
        manager = MagicMock()
        manager.get_tool = lambda n: {"input_schema": {}} if n == name else None
        manager.execute_tool = AsyncMock(return_value={"success": True})
        alert = next(t for t in build_agent_tools(manager, MagicMock()) if t.name == name)
        return run(alert.execute({"url": url})), manager.execute_tool

    @pytest.mark.parametrize("name", ["register_price_alert", "register_budget_alert"])
    def test_an_address_with_its_key_taken_out_is_refused(self, name):
        result, call = self._run(name, f"https://chat.example.com/v1/spaces?key={REDACTED}")
        assert result == {"success": False, "error": ADDRESS_WITH_SECRET}
        call.assert_not_called()

    @pytest.mark.parametrize("name", ["register_price_alert", "register_budget_alert"])
    def test_other_addresses_work(self, name):
        result, call = self._run(name, "https://example.com/hook")
        assert result == {"success": True}
        call.assert_awaited_once()


def test_support_chat_takes_out_passwords_too(tmp_path):
    env = build_env(tmp_path, [say("ok")])
    try:
        done = run(env.agent.chat(f"my password is {WORD}, help", None, client_ip="1.1.1.1"))
        kept = run(env.conversations.get_or_create(done.conversation_id))[1].to_messages()
        assert WORD not in str(env.backend.calls) + str(kept) and "help" in str(kept)
    finally:
        env.stop()


def test_a_tool_error_is_logged_without_the_key(env, caplog):
    env.backend.script = [tool("missing_tool"), say("done")]
    failing = SimpleNamespace(name="missing_tool", to_llm_schema=lambda: {"name": "missing_tool"},
                              execute=AsyncMock(side_effect=ValueError(f"bad {KEYS['groq']}")))
    env.agent._tools = [failing]
    with caplog.at_level(logging.DEBUG):
        run(env.agent.chat("hello"))
    assert "missing_tool" in caplog.text and KEYS["groq"] not in caplog.text


# ---------------------------------------------------------------------------------- the activity log

ADDRESS = "203.0.113.77"


class TestActivityLog:
    @pytest.fixture(autouse=True)
    def _configured(self):
        configure_log_privacy()

    @pytest.mark.parametrize("name", ["httpx", "httpcore", "httpcore.connection"])
    def test_requests_the_server_makes_are_not_listed(self, name, caplog):
        logger = logging.getLogger(name)
        assert not logger.isEnabledFor(logging.INFO) and logger.isEnabledFor(logging.WARNING)

    def test_access_lines_have_no_address(self, caplog):
        access = logging.getLogger("uvicorn.access")
        with caplog.at_level(logging.INFO, logger="uvicorn.access"):
            access.info('%s - "%s %s HTTP/%s" %d', f"{ADDRESS}:5000", "GET", "/pricing", "1.1", 200)
        assert '- - "GET /pricing HTTP/1.1" 200' in caplog.text and ADDRESS not in caplog.text

    def test_other_lines_pass_unchanged(self):
        record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, "started %s", ("ok",), None)
        assert AccessLogFilter().filter(record) and record.getMessage() == "started ok"

    def test_configuring_twice_adds_one_filter(self):
        configure_log_privacy()
        filters = logging.getLogger("uvicorn.access").filters
        assert sum(isinstance(f, AccessLogFilter) for f in filters) == 1

    def test_caller_tag(self):
        assert caller_tag(ADDRESS) == caller_tag(ADDRESS) != caller_tag("203.0.113.78")
        assert len(caller_tag(ADDRESS)) == 8 and caller_tag(None) == caller_tag("unknown")

    @pytest.mark.parametrize("path", ["/telemetry/overview", "/router/recommend", "/pricing/public",
                                      "/agent/conversations"])
    def test_no_request_writes_the_callers_address(self, path, caplog):
        pytest.importorskip("fastapi")
        from fastapi.testclient import TestClient
        import src.main as main_module

        with patch.object(main_module.settings, "mcp_api_key", "test-operator-key"), \
                patch.object(main_module.GeolocationService, "get_geolocation", AsyncMock(return_value=None)), \
                caplog.at_level(logging.DEBUG):
            TestClient(main_module.app).get(path, headers={"x-forwarded-for": ADDRESS, "fly-client-ip": ADDRESS})
        assert ADDRESS not in caplog.text
        if path == "/agent/conversations":
            assert "Authentication failed" in caplog.text and caller_tag(ADDRESS) in caplog.text

    def test_lookup_lines(self, caplog):
        """The real client library, with a local stand-in for the network."""
        httpx = pytest.importorskip("httpx")
        if not hasattr(httpx, "MockTransport"):
            pytest.skip("needs the real httpx")
        pytest.importorskip("fastapi")
        import src.main  # noqa: F401  (configures logging the way the server does)
        from src.services.geolocation import GeolocationService

        real = httpx.AsyncClient
        answer = {"status": "success", "country": "Germany", "countryCode": "DE"}

        def _client(**kwargs):
            return real(transport=httpx.MockTransport(lambda request: httpx.Response(200, json=answer)), **kwargs)

        GeolocationService._geolocation_cache.pop(ADDRESS, None)
        with patch("src.services.geolocation.httpx.AsyncClient", _client), caplog.at_level(logging.DEBUG):
            found = run(GeolocationService.get_geolocation(ADDRESS))
        GeolocationService._geolocation_cache.pop(ADDRESS, None)
        assert found["country_code"] == "DE"
        assert ADDRESS not in caplog.text
