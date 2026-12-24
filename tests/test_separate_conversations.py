"""Pricing and support conversations are separate (v1.99.2), on both conversation stores."""
import asyncio
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from agent.conversation import ConversationStore, SQLiteConversationStore  # noqa: E402
from agent.pricing_agent import PricingAgent  # noqa: E402
from agent.support_agent import new_conversation_id, valid_conversation_id  # noqa: E402
from mcp.caller import ANONYMOUS  # noqa: E402
from mcp.tools.ask_agent import AskAgentTool  # noqa: E402
from tests.support_helpers import FakeBackend, build_env, caller_for, say  # noqa: E402

MARKER = "my blue bicycle question"  # plain words: a long token would be redacted


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(params=["memory", "sqlite"])
def env(request, tmp_path):
    if request.param == "memory":
        store = ConversationStore()
    else:
        store = SQLiteConversationStore(str(tmp_path / "conversations.db"))
        run(store.initialize())
    support = build_env(tmp_path, [say("support one"), say("support two"), say("support three")])
    support.agent._conversation_store = store
    backend = FakeBackend([say("pricing one"), say("pricing two"), say("pricing three")])
    pricing = PricingAgent(tool_manager=MagicMock())
    pricing._conversation_store = store
    pricing._llm_backend = backend
    pricing._initialized = True
    yield SimpleNamespace(store=store, support=support, pricing=pricing, backend=backend,
                          me=caller_for(support.customers["free"]))
    support.stop()


async def _plain(agent, message, conversation_id=None):
    return (await agent.chat(message, conversation_id)).conversation_id


async def _stream(agent, message, conversation_id=None):
    events = [event async for event in agent.chat_stream(message, conversation_id)]
    return next(event["conversation_id"] for event in events if event["type"] == "answer")


async def _tool(agent, message, conversation_id=None):
    out = await AskAgentTool(agent).execute({"message": message, "conversation_id": conversation_id})
    assert out["success"] is True
    return out["conversation_id"]


WAYS = pytest.mark.parametrize("ask", [_plain, _stream, _tool], ids=["chat", "stream", "ask_agent"])


def _turns(env, conversation_id):
    return run(env.store.get_or_create(conversation_id))[1].to_messages()


def _start_support(env, caller):
    return run(env.support.agent.chat(MARKER, None, caller=caller, client_ip="1.1.1.1")).conversation_id


@WAYS
@pytest.mark.parametrize("identified", [True, False], ids=["with-key", "anonymous"])
def test_pricing_chat_starts_its_own_conversation(env, ask, identified):
    support_id = _start_support(env, env.me if identified else ANONYMOUS)
    before = _turns(env, support_id)
    assert before[0]["content"] == MARKER

    pricing_id = run(ask(env.pricing, "what did I say earlier?", support_id))

    assert pricing_id != support_id and not valid_conversation_id(pricing_id)
    assert [m["content"] for m in env.backend.calls[0]["messages"]] == ["what did I say earlier?"]
    assert MARKER not in str(env.backend.calls)
    assert _turns(env, support_id) == before  # nothing was added to it either


@WAYS
def test_a_conversation_kept_for_an_organisation_stays_as_it_is(env, ask):
    async def seed():
        cid, history = await env.store.get_or_create("some-other-id", org_id="orgA")
        history.add("user", MARKER)
        await env.store.save(cid, history, org_id="orgA")
    run(seed())
    assert run(ask(env.pricing, "hello", "some-other-id")) != "some-other-id"
    assert MARKER not in str(env.backend.calls)
    assert len(_turns(env, "some-other-id")) == 1


@WAYS
def test_an_unused_support_id_is_not_taken(env, ask):
    unused = new_conversation_id()
    assert run(ask(env.pricing, "hello", unused)) != unused
    assert _turns(env, unused) == []


@WAYS
def test_pricing_conversations_continue_as_before(env, ask):
    first = run(ask(env.pricing, "first question"))
    assert run(ask(env.pricing, "second question", first)) == first
    assert [m["content"] for m in env.backend.calls[1]["messages"]] == [
        "first question", "pricing one", "second question"]
    # A caller's own id is kept too.
    assert run(ask(env.pricing, "third question", "my-session")) == "my-session"


def test_support_conversation_continues_after_the_pricing_chat_was_used(env):
    support_id = _start_support(env, env.me)
    run(_plain(env.pricing, "hello", support_id))
    again = run(env.support.agent.chat("and now?", support_id, caller=env.me, client_ip="1.1.1.1"))
    assert again.conversation_id == support_id
    assert [m["content"] for m in env.support.backend.calls[1]["messages"]] == [MARKER, "support one", "and now?"]


class TestOverHttp:
    @pytest.fixture
    def client(self, env):
        pytest.importorskip("fastapi")
        from fastapi.testclient import TestClient
        import src.main as main_module

        async def _pricing():
            return env.pricing

        async def _support():
            return env.support.agent

        async def _caller(request):
            return env.me if request.headers.get("x-api-key") else ANONYMOUS

        main_module._rate_limit_store.clear()
        with patch.object(main_module, "get_pricing_agent", _pricing), \
                patch.object(main_module, "get_support_agent", _support), \
                patch.object(main_module, "_resolve_mcp_caller", _caller):
            yield TestClient(main_module.app)
        main_module._rate_limit_store.clear()

    @pytest.mark.parametrize("path", ["/agent/chat", "/agent/chat/stream"])
    def test_each_chat_keeps_its_own(self, env, client, path):
        support_id = _start_support(env, env.me)
        response = client.post(path, json={"message": "what did I say?", "conversation_id": support_id})
        assert response.status_code == 200
        assert support_id not in response.text and MARKER not in response.text
        assert MARKER not in str(env.backend.calls)
        assert len(_turns(env, support_id)) == 2
