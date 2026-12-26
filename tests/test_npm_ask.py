"""`npx -y llm-pricing-mcp ask` (npm 1.5.0) against a local stand-in for POST /agent/chat."""
import json
import os
import shutil
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

project_root = Path(__file__).parent.parent
PKG_DIR = project_root / "npm" / "llm-pricing-mcp"
BRIDGE = PKG_DIR / "bin" / "llm-pricing-mcp.js"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


@pytest.fixture
def serve():
    servers, seen = [], []

    def start(body, status=200):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                sent = self.rfile.read(int(self.headers["Content-Length"]))
                seen.append((self.path, dict(self.headers), json.loads(sent)))
                self.send_response(status)
                self.end_headers()
                self.wfile.write((body if isinstance(body, str) else json.dumps(body)).encode())

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}/mcp"

    start.seen = seen
    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def cli(url, *args, key="-".join(["test", "ask", "key"])):
    env = {**os.environ, "LLM_PRICING_MCP_URL": url, "LLM_PRICING_API_KEY": key}
    return subprocess.run(["node", str(BRIDGE), *args], capture_output=True, text=True, encoding="utf-8", timeout=20,
                          env=env, stdin=subprocess.DEVNULL)


def test_it_sends_the_words_and_prints_only_the_answer(serve):
    result = cli(serve({"reply": "Use model X.\n\n- because"}), "ask", "which", "model for research?")
    path, _, sent = serve.seen[0]
    assert (path, sent) == ("/agent/chat", {"message": "which model for research?"}) and len(serve.seen) == 1
    assert result.returncode == 0 and result.stdout == "Use model X.\n\n- because\n"


def test_it_says_what_happens_to_the_words(serve):
    said = cli(serve({"reply": "ok"}), "ask", "hi").stderr
    for text in ("Sending your question to 127.0.0.1", "An AI model answers it", "stored for up to 90 days", "can be wrong"):
        assert text in said


def test_the_key_is_never_sent(serve):
    result = cli(serve({"reply": "ok"}), "ask", "hi")
    assert "test-ask-key" not in str(serve.seen) + result.stdout + result.stderr


def test_the_answer_cannot_repaint_the_terminal(serve):
    out = cli(serve({"reply": "a\x1b[31mb\x07\u202ec\r\n\td"}), "ask", "hi").stdout
    assert out == "a[31mbc\n\td\n"


@pytest.mark.parametrize("status,body,said", [
    (429, {"detail": "The chat has used today's allowance."}, "used today's allowance"), (429, "busy", "too many questions"),
    (503, {"detail": "internal"}, "not available"), (504, {"detail": "x"}, "too long"), (500, {"detail": "internal"}, "HTTP 500"),
    (200, "not json", "sent no answer"), (200, {"reply": " "}, "sent no answer")])
def test_trouble_is_said_plainly(serve, status, body, said):
    result = cli(serve(body, status), "ask", "hi")
    assert result.returncode == 1 and said in result.stderr and not result.stdout
    assert "internal" not in result.stderr and "    at " not in result.stderr


@pytest.mark.parametrize("args", [[], [" "], ["--bogus"], ["x" * 10_001]])
def test_wrong_use_shows_the_help_and_sends_nothing(serve, args):
    result = cli(serve({"reply": "ok"}), "ask", *args)
    assert result.returncode == 2 and 'ask "your question"' in result.stderr and not serve.seen


def test_help_lists_both_commands(serve):
    both, one = cli(serve({}), "--help"), cli(serve({}), "ask", "--help")
    assert both.returncode == one.returncode == 0 and not serve.seen
    assert "llm-pricing-mcp pick [" in both.stdout and 'llm-pricing-mcp ask "' in both.stdout
    assert "Your question is sent to the server" in one.stdout and "pick [" not in one.stdout


def test_every_command_file_is_in_the_package():
    listed = json.loads((PKG_DIR / "package.json").read_text(encoding="utf-8"))["files"]
    assert {f"bin/{f.name}" for f in (PKG_DIR / "bin").iterdir()} <= set(listed)
