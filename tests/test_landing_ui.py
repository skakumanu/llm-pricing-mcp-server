"""The homepage asks what the work is and gives the same answer as `npx -y llm-pricing-mcp pick`.

It runs the npm command's own code in the browser, so the two can't disagree. It stays short:
plans, set-up steps and the grid of tools live on their own pages and are one link away.
"""
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from fastapi.testclient import TestClient  # noqa: E402
from scripts import sync_nav, sync_pick  # noqa: E402
from src.main import app  # noqa: E402
from src.models.pricing import PerformanceMetrics  # noqa: E402
from src.services import pick as rule  # noqa: E402

client = TestClient(app)

OPERATOR_ONLY = ["list_price_alerts", "delete_price_alert", "list_conversations", "delete_conversation",
                 'href="/conversations"', "Chat history"]


@pytest.fixture(scope="module")
def landing():
    resp = client.get("/")
    assert resp.status_code == 200
    return resp.text


def _body(html):
    """What a visitor can read: no styles and no scripts."""
    return re.sub(r"<(script|style)>.*?</\1>", "", html[html.index("<body>"):], flags=re.S)


@pytest.mark.parametrize("text", OPERATOR_ONLY)
def test_operator_only_surfaces_are_not_advertised(landing, text):
    assert text not in landing


def test_the_homepage_runs_the_npm_commands_own_code(landing):
    assert sync_pick.block() in landing, "run python scripts/sync_pick.py"
    assert sync_pick.main(["--check"]) == 0


def test_the_homepage_asks_one_question_and_stays_short(landing):
    body = _body(landing)
    assert body.count("<form") == 1 and body.count("<h1>") == 1 and body.count("<h2") == 1
    words = re.sub(r"<[^>]+>", " ", body).split()
    assert len(words) < 200, f"the homepage has {len(words)} words before its answer; it is meant to stay short"


def test_every_page_that_left_the_menu_or_the_homepage_is_still_linked(landing):
    for path in ("/calculator", "/trends", "/history", "/widget", "/whats-new", "/billing", "/faq", "/compare",
                 "/chat", "/mcp-setup", "/api-docs", "/data-quality"):
        assert f'href="{path}"' in landing, path


def test_old_links_into_the_homepage_still_land_on_something(landing):
    for part in ("features", "mcp", "pricing", "tools"):
        assert f'id="{part}"' in landing, part


def test_untrue_claims_stay_off_the_homepage(landing):
    for claim in ("Most popular", "no code changes", "Drop-in replacement"):
        assert claim.lower() not in landing.lower(), claim


def test_the_figures_on_the_homepage_carry_their_credit(landing):
    for part in ("https://epoch.ai/eci", "Epoch AI", "https://creativecommons.org/licenses/by/4.0/",
                 "a.credit", "a.published_on", "makes some of the models in it", "Your own tasks will cost something else"):
        assert part in landing, part


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
class TestTheAnswerInTheBrowser:
    """The page's own script, run in node with a stand-in page: only the part that asks for the answer."""

    @staticmethod
    def _answer():
        """What GET /pick answers for coding, from the real rule."""
        tests = json.loads((project_root / "data" / "task_costs.json").read_text(encoding="utf-8"))["tests"]
        models = []
        for test in tests:
            about = {k: v for k, v in test.items() if k != "results"}
            for r in test["results"]:
                price_in, price_out = r["price_per_1m"]
                models.append(PerformanceMetrics(**{
                    "model_name": r["model_name"], "provider": r["provider"], "quality_score": 80,
                    "cost_per_input_token": price_in / 1e6, "cost_per_output_token": price_out / 1e6,
                    "task_costs": [{**about, "levels": [{"effort": e, **v} for e, v in r["levels"].items()]}],
                    "speed_source_kind": "estimate",
                }))
        return [rule.answer(models, rule.reading_for("coding")).results[0]]

    def ask(self, *questions):
        html = (project_root / "static" / "landing" / "index.html").read_text(encoding="utf-8")
        code = html[html.index(sync_pick.START):html.index("  // el(")]
        script = f"""
const location = {{ origin: "http://server" }}, asked = [];
globalThis.fetch = async (url) => {{ asked.push(url); return {{ ok: true, status: 200, json: async () => ({{
  results: url.includes("kind=coding") ? {json.dumps(self._answer())} : [{{ kind: new URL(url).searchParams.get("kind") }}], text: "" }}) }}; }};
{code}
  (async () => {{
    const answers = [];
    for (const q of {json.dumps(questions)}) answers.push(await pick(q));
    console.log(JSON.stringify({{ asked, answers }}));
  }})();
}})();"""
        run = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert run.returncode == 0, run.stderr
        return json.loads(run.stdout)

    def test_no_words_gives_the_coding_pick(self):
        (answer,), = self.ask("")["answers"]
        assert answer["kind"] == "coding" and answer["pick"]["effort"]

    def test_words_are_read_in_the_browser_and_never_sent(self):
        got = self.ask("fix a python bug", "write a sales email", "3d")
        assert got["asked"] == ["http://server/pick?kind=coding", "http://server/pick?kind=general&level=everyday",
                                "http://server/pick?kind=3d"], "the kind of work, and none of the words"
        assert [a[0]["kind"] for a in got["answers"]] == ["coding", "general", "3d"]

    def test_dashes_are_words_here_and_not_options(self):
        assert self.ask("--max-cost email", "- fix a python bug")["answers"][1][0]["kind"] == "coding"


def test_the_menu_is_short():
    assert len(sync_nav.CANONICAL_LINKS) == 5
