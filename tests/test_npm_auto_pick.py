"""`npx -y llm-pricing-mcp auto-pick` in a throwaway home folder, against a local server that answers GET /pick with the real rule."""
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.models.pricing import PerformanceMetrics  # noqa: E402
from src.services import pick as rule  # noqa: E402
from src.services.model_names import newest_of  # noqa: E402

BRIDGE = project_root / "npm" / "llm-pricing-mcp" / "bin" / "llm-pricing-mcp.js"
HELPERS = ("coding-work", "hard-work", "quick-work")
ROUTER = ".agents/model-routers/auto-pick.model-router.yaml"
ABOUT = {"test": "A test", "measures": "tasks", "credit": "Test by Somebody", "cost_basis": "x", "score_meaning": "x", "url": "https://example.com/test",
         "published_on": "2026-12-01"}

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def _model(name, price_in, price_out, quality, levels=None, provider="Anthropic"):
    costs = [{**ABOUT, "levels": [{"effort": e, "cost_usd": c, "score": s} for e, c, s in levels]}] if levels else []
    return {"model_name": name, "provider": provider, "cost_per_input_token": price_in / 1e6,
            "cost_per_output_token": price_out / 1e6, "quality_score": quality, "task_costs": costs, "speed_source_kind": "estimate"}


MODELS = [
    _model("claude-opus-5-6", 4, 20, 87, [("low", 1.3, 56), ("xhigh", 3.1, 58)]),
    _model("claude-opus-5-5", 4, 20, 84, [("low", 0.1, 57)]),  # best value, but an older version
    _model("claude-fable-5-2", 8, 40, 95, [("max", 9, 90)]),  # best score, but can ask for extra credits
    _model("claude-haiku-5-5", 0.1, 0.5, 80),
]


@pytest.fixture
def server():
    state = {"models": MODELS, "at_once": 0, "most_at_once": 0, "down_for": 0}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            state["at_once"] += 1
            state["most_at_once"] = max(state["most_at_once"], state["at_once"])
            time.sleep(0.02)
            try:
                self.answer()
            finally:
                state["at_once"] -= 1

        def answer(self):
            if state["down_for"]:
                state["down_for"] -= 1
                self.send_response(502)
                self.end_headers()
                return
            asked = dict(parse_qsl(urlsplit(self.path).query))
            models = [PerformanceMetrics(**m) for m in state["models"]]
            if "newest" in asked:
                models = newest_of(models, asked["newest"].split(","))
            found = rule.answer(models, rule.reading_for(asked["kind"], asked.get("level")))
            self.send_response(200 if found else 503)
            self.end_headers()
            body = {"results": found.results, "text": found.text} if found else {"detail": rule.no_figures(asked["kind"])}
            self.wfile.write(json.dumps(body).encode())

        def log_message(self, *args):
            pass

    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    state["url"] = f"http://127.0.0.1:{httpd.server_port}/mcp"
    yield state
    httpd.shutdown()
    httpd.server_close()


@pytest.fixture
def auto_pick(tmp_path, server):
    for folder in (".claude", ".vscode", ".cursor"):
        (tmp_path / folder).mkdir()

    def run(*args, code=0, **kwargs):
        env = {**os.environ, "HOME": str(tmp_path), "USERPROFILE": str(tmp_path), "CLAUDE_CONFIG_DIR": "",
               "LLM_PRICING_MCP_URL": server["url"]}
        done = subprocess.run(["node", str(BRIDGE), "auto-pick", *args], capture_output=True, encoding="utf-8",
                              timeout=30, env=env, **{"stdin": subprocess.DEVNULL, **kwargs})
        assert done.returncode == code, done.stdout + done.stderr
        return done.stdout + done.stderr

    return run


def _files(home):
    return sorted(p.relative_to(home).as_posix() for p in home.rglob("*") if p.is_file())


def test_it_shows_the_plan_and_writes_nothing_without_a_yes(auto_pick, tmp_path):
    out = auto_pick("--show")
    assert "Nothing was written" in out and "model: claude-opus-5-6[effort=low]" in out
    assert ABOUT["credit"] in out and ABOUT["url"] in out
    assert _files(tmp_path) == []


def test_each_tool_gets_models_under_the_names_it_uses(auto_pick, tmp_path):
    auto_pick("--yes")
    assert _files(tmp_path) == sorted([ROUTER, *(f"{d}/agents/{h}.md" for d in (".claude", ".cursor") for h in HELPERS)])

    def head(tool, helper):
        return re.search(r"^model: .*?(?=\n---)", (tmp_path / tool / "agents" / f"{helper}.md").read_text(), re.M | re.S)[0]

    assert [head(".claude", h) for h in HELPERS] == [
        "model: claude-opus-5-6\neffort: low", "model: claude-opus-5-6\neffort: xhigh", "model: haiku"]
    assert [head(".cursor", h) for h in HELPERS] == [
        "model: claude-opus-5-6[effort=low]", "model: claude-opus-5-6[effort=xhigh]", "model: claude-haiku-5-5"]
    router = (tmp_path / ROUTER).read_text()
    assert re.findall(r"^    (?:model|effort): .*", router, re.M) == [
        "    model: claude-opus-5.6", "    effort: low", "    model: [claude-opus-5.6, opus, sonnet]", "    effort: xhigh",
        "    model: [claude-haiku-5.5, haiku]"]


def test_it_sets_up_only_the_tools_that_are_there_or_named(auto_pick, tmp_path):
    shutil.rmtree(tmp_path / ".cursor")
    shutil.rmtree(tmp_path / ".vscode")
    auto_pick("--yes")
    assert _files(tmp_path) == [f".claude/agents/{h}.md" for h in HELPERS]
    auto_pick("vscode", "--yes")
    assert ROUTER in _files(tmp_path)
    shutil.rmtree(tmp_path / ".claude")
    shutil.rmtree(tmp_path / ".agents")
    assert "found here" in auto_pick("--yes", code=2)


def test_running_it_again_follows_new_figures(auto_pick, server, tmp_path):
    auto_pick("claude", "--yes")
    assert "Nothing to write" in auto_pick("claude", "--yes")
    server["models"] = [*MODELS, _model("claude-sonnet-5-7", 2, 10, 86, [("medium", 0.5, 57)])]
    assert "update" in auto_pick("claude")
    auto_pick("claude", "--yes")
    assert "model: claude-sonnet-5-7\neffort: medium" in (tmp_path / ".claude/agents/coding-work.md").read_text()


def test_a_better_model_from_another_maker_is_named(auto_pick, server):
    server["models"] = [*MODELS[:1], MODELS[3], _model("gpt-9", 0.1, 0.4, 90, [("low", 0.1, 60)], provider="OpenAI")]
    assert "gpt-9 from OpenAI would be the pick for coding-work" in auto_pick("claude")


def test_the_same_model_on_other_servers_is_not_called_better(auto_pick, server):
    current = [MODELS[0], MODELS[3]]
    server["models"] = [*({**m, "model_name": f"host-{m['model_name']}", "provider": "A host"} for m in current), *current]
    assert "Among all makers" not in auto_pick("claude")


def test_files_it_did_not_write_or_that_were_edited_stay(auto_pick, tmp_path):
    agents = tmp_path / ".claude" / "agents"
    agents.mkdir()
    (agents / "quick-work.md").write_text("mine")
    auto_pick("claude", "--yes")
    edited = agents / "hard-work.md"
    edited.write_text(edited.read_text().replace("xhigh", "max"))
    before = edited.read_text()
    for out in (auto_pick("claude", "--yes"), auto_pick("--undo")):
        assert "already have a file with this name" in out and "it was edited" in out
    assert (agents / "quick-work.md").read_text() == "mine" and edited.read_text() == before
    assert not (agents / "coding-work.md").exists()


def test_undo_removes_everything_it_wrote_even_with_windows_line_endings(auto_pick, tmp_path):
    auto_pick("--yes")
    for file in (tmp_path / ".claude" / "agents").iterdir():
        file.write_bytes(file.read_bytes().replace(b"\n", b"\r\n"))
    auto_pick("--undo")
    assert _files(tmp_path) == []
    assert "Nothing to remove" in auto_pick("--undo")


@pytest.mark.skipif(os.name == "nt", reason="needs a Unix terminal")
@pytest.mark.parametrize("reply, written", [("y", True), ("n", False), ("", False)])
def test_in_a_terminal_it_asks_first(auto_pick, tmp_path, reply, written):
    import pty
    ours, theirs = pty.openpty()
    os.write(ours, f"{reply}\n".encode())
    out = auto_pick("claude", stdin=theirs)
    os.close(ours)
    os.close(theirs)
    assert "Write these 3 files? (y/N)" in out
    assert bool(_files(tmp_path)) is written


def test_no_figures_means_no_files(auto_pick, server, tmp_path):
    server["models"] = [MODELS[3]]
    assert "Nothing was written" in auto_pick("--yes", code=1)
    assert _files(tmp_path) == []


def test_it_asks_one_question_at_a_time(auto_pick, server):
    auto_pick("--show")
    assert server["most_at_once"] == 1


def test_a_server_that_is_starting_again_gets_a_second_try(auto_pick, server, tmp_path):
    server["down_for"] = 1
    assert "Nothing was written" in auto_pick("--show")
    server["down_for"] = 2
    assert "answered HTTP 502" in auto_pick("--yes", code=1) and _files(tmp_path) == []


def test_wrong_words_get_the_help_text(auto_pick):
    assert "Unknown tool: emacs" in auto_pick("emacs", code=2)
    assert "Unknown option: --force" in auto_pick("--force", code=2)
