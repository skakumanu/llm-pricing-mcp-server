"""The short tool list (v1.108.0): POST /mcp?tools=short and LLM_PRICING_TOOLS=short.

The promise to existing setups (docs/BACKWARDS_COMPATIBILITY.md) is pinned here too: the plain
address lists every tool and answers ``initialize`` exactly as before.
"""
import asyncio
import json
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import src.main as main
from mcp.server import MCPServer
from mcp.tools.tool_manager import SHORT_LIST_TOOLS, ToolManager, wants_short_list

ROOT = Path(__file__).parent.parent
SHORT_URL = "https://llm-pricing-api.fly.dev/mcp?tools=short"
ALL_TOOLS = set(ToolManager().tools)


@pytest.fixture(scope="module")
def client():
    return TestClient(main.app, raise_server_exceptions=False)


def _rpc(client, method, params=None, path="/mcp", headers=None):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    resp = client.post(path, json=body, headers=headers)
    assert resp.status_code == 200
    return resp.json()["result"]


def _names(result):
    return [t["name"] for t in result["tools"]]


def test_short_address_lists_the_short_set(client):
    assert _names(_rpc(client, "tools/list", path="/mcp?tools=short")) == list(SHORT_LIST_TOOLS)
    assert _names(_rpc(client, "tools/list", path="/mcp?tools=SHORT")) == list(SHORT_LIST_TOOLS)


@pytest.mark.parametrize("path", ["/mcp", "/mcp?tools=all", "/mcp?tools=", "/mcp?tools=shrot", "/mcp?other=short"])
def test_any_other_address_lists_every_tool(client, path):
    assert set(_names(_rpc(client, "tools/list", path=path))) == ALL_TOOLS


def test_a_listed_tool_is_described_the_same_on_both_addresses(client):
    full = {t["name"]: t for t in _rpc(client, "tools/list")["tools"]}
    for tool in _rpc(client, "tools/list", path="/mcp?tools=short")["tools"]:
        assert tool == full[tool["name"]]


def test_plain_initialize_is_unchanged(client):
    assert set(_rpc(client, "initialize")) == {"protocolVersion", "capabilities", "serverInfo"}


def test_short_initialize_says_how_to_list_the_rest(client):
    result = _rpc(client, "initialize", path="/mcp?tools=short")
    assert "8 of this server's 32 tools" in result["instructions"]
    assert "removing tools=short" in result["instructions"]


def test_a_tool_off_the_short_list_still_runs_by_name(client):
    call = {"name": "get_ide_pricing", "arguments": {"provider": "Cursor"}}
    hidden = {"name": "get_cache_stats", "arguments": {}}
    for params in (call, hidden):
        result = _rpc(client, "tools/call", params, path="/mcp?tools=short")
        assert json.loads(result["content"][0]["text"])["success"] is True


def test_the_short_list_does_not_change_who_may_call_a_tool(client):
    for path in ("/mcp", "/mcp?tools=short"):
        result = _rpc(client, "tools/call", {"name": "list_conversations", "arguments": {}}, path=path)
        assert json.loads(result["content"][0]["text"])["error_code"] == "operator_key_required"


def test_every_short_list_tool_exists_and_is_open_to_everyone():
    tm = ToolManager()
    assert len(set(SHORT_LIST_TOOLS)) == len(SHORT_LIST_TOOLS) == 8
    assert {tm.caller_access(name) for name in SHORT_LIST_TOOLS} == {"public"}


def test_no_short_list_tool_points_at_a_tool_the_assistant_cannot_see():
    hidden = ALL_TOOLS - set(SHORT_LIST_TOOLS)
    for tool in ToolManager().list_tools(short=True):
        words = set(re.findall(r"\w+", json.dumps(tool)))
        assert not words & hidden, tool["name"]


def _stdio(server, method):
    return asyncio.run(server._handle_request({"jsonrpc": "2.0", "id": 1, "method": method}))["result"]


def test_local_server_short_list_is_opt_in():
    assert set(_names(_stdio(MCPServer(), "tools/list"))) == ALL_TOOLS
    assert "instructions" not in _stdio(MCPServer(), "initialize")
    short = MCPServer(short_list=True)
    assert _names(_stdio(short, "tools/list")) == list(SHORT_LIST_TOOLS)
    assert "LLM_PRICING_TOOLS=short" in _stdio(short, "initialize")["instructions"]


@pytest.mark.parametrize("value,expected", [(None, False), ("", False), ("all", False), (" Short ", True)])
def test_only_the_word_short_shortens_the_list(value, expected):
    assert wants_short_list(value) is expected


def test_setup_pages_hand_out_the_short_address_and_name_its_tools():
    for rel in ("README.md", "docs/MCP_QUICK_START.md", "static/mcp-setup/index.html"):
        text = (ROOT / rel).read_text(encoding="utf-8")
        assert SHORT_URL in text, rel
        start = text.index("tools=short` lists only" if rel == "README.md" else
                           "The 8 main tools:" if rel.endswith(".md") else 'id="mcp-tool-lists"')
        assert [n for n in SHORT_LIST_TOOLS if n not in text[start:start + 900]] == [], rel


def test_key_setups_keep_the_full_address():
    """The examples that send a service key must not hide the tools the key is for."""
    page = (ROOT / "static/mcp-setup/index.html").read_text(encoding="utf-8")
    key_step = page[page.index('id="mcp-service-key"'):]
    key_step = key_step[:key_step.index("Restart your client")]
    assert key_step.count("https://llm-pricing-api.fly.dev/mcp") == 2 and SHORT_URL not in key_step
