"""Tests for the /compare static UI endpoint."""
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from fastapi.testclient import TestClient  # noqa: E402
from src.main import app  # noqa: E402

client = TestClient(app)
HEADERS = {"x-api-key": "test-key"}


class TestCompareUIMount:
    """Static file serving for /compare."""

    def test_compare_returns_200(self):
        resp = client.get("/compare/", follow_redirects=True)
        assert resp.status_code == 200

    def test_compare_content_type_html(self):
        resp = client.get("/compare/", follow_redirects=True)
        assert "text/html" in resp.headers["content-type"]

    def test_compare_contains_model_comparison_title(self):
        resp = client.get("/compare/", follow_redirects=True)
        assert "Model Comparison" in resp.text

    def test_compare_contains_selector_bar(self):
        resp = client.get("/compare/", follow_redirects=True)
        assert "slot-row" in resp.text

    def test_compare_contains_compare_grid(self):
        resp = client.get("/compare/", follow_redirects=True)
        assert "compare-grid" in resp.text

    def test_compare_contains_cost_table(self):
        resp = client.get("/compare/", follow_redirects=True)
        assert "cost-table" in resp.text

    def test_compare_shows_each_cost_once(self):
        """The cards, the bar chart and the volume table repeated one price; the calculator works out amounts."""
        html = client.get("/compare/", follow_redirects=True).text
        for gone in ("volume-tab", "bar-chart", "btn-compare"):
            assert gone not in html, gone
        assert 'href="/calculator"' in html and 'href="/trends"' in html

    def test_compare_nav_links_present(self):
        resp = client.get("/compare/", follow_redirects=True)
        html = resp.text
        assert "/chat" in html
        assert "/calculator" in html
        assert "/compare" in html

    def test_compare_no_api_key_required(self):
        """Static UI should be accessible without an API key."""
        resp = client.get("/compare/", follow_redirects=True)
        assert resp.status_code == 200

    def test_compare_references_pricing_api(self):
        resp = client.get("/compare/", follow_redirects=True)
        assert "/pricing" in resp.text

    def test_compare_references_performance_api(self):
        resp = client.get("/compare/", follow_redirects=True)
        assert '"/performance"' in resp.text

    def test_compare_references_use_cases_api(self):
        resp = client.get("/compare/", follow_redirects=True)
        assert '"/use-cases"' in resp.text

    def test_compare_index_html_exists(self):
        html_path = project_root / "static" / "compare" / "index.html"
        assert html_path.exists()

    def test_compare_index_has_performance_metrics(self):
        html_path = project_root / "static" / "compare" / "index.html"
        content = html_path.read_text(encoding="utf-8")
        assert "throughput" in content.lower() or "Throughput" in content

    def test_compare_index_has_context_window(self):
        html_path = project_root / "static" / "compare" / "index.html"
        content = html_path.read_text(encoding="utf-8")
        assert "context_window" in content or "Context Window" in content

    def test_compare_index_labels_estimated_speeds(self):
        content = (project_root / "static" / "compare" / "index.html").read_text(encoding="utf-8")
        assert 'perf.speed_source_kind !== "measured"' in content
        assert '" (estimate)"' in content

    def test_ide_compare_does_not_sort_by_estimated_latency(self):
        content = (project_root / "static" / "ide-compare" / "index.html").read_text(encoding="utf-8")
        assert "latency_asc" not in content
        assert "Latency (estimate)" in content

    def test_compare_index_has_latency(self):
        html_path = project_root / "static" / "compare" / "index.html"
        content = html_path.read_text(encoding="utf-8")
        assert "latency" in content.lower()

    def test_compare_says_where_each_price_came_from(self):
        content = (project_root / "static" / "compare" / "index.html").read_text(encoding="utf-8")
        assert 'm.price_source_kind === "registry"' in content
        assert "Not confirmed with the provider." in content

    def test_compare_card_links_use_a_readable_color(self):
        """Browser-default blue is nearly unreadable on the dark cards."""
        content = (project_root / "static" / "compare" / "index.html").read_text(encoding="utf-8")
        assert ".cost-label a { color: var(--accent2); }" in content


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
class TestCompareSearch:
    """The page's own findModels(), run in node: what typing into a model box finds."""

    MODELS = [
        ("Azure OpenAI", "gpt-6.2-sol"), ("Databricks", "system.ai.claude-sonnet-5-6"), ("Groq", "llama-3.1-70b"),
        ("Anthropic", "claude-sonnet-5"), ("Anthropic", "claude-sonnet-5-6"), ("OpenAI", "gpt-4o-256k"),
        ("OpenAI", "gpt-6.2-sol"),
    ]

    def search(self, *queries):
        page = (project_root / "static" / "compare" / "index.html").read_text(encoding="utf-8")
        code = page[page.index("function dashed("):page.index("function showChoice(")]
        models = json.dumps([{"provider": p, "model_name": n} for p, n in self.MODELS])
        script = (f"const _allModels = {models};\n{code}\n"
                  f"console.log(JSON.stringify({json.dumps(queries)}.map(q => findModels(q)"
                  ".map(m => [m.provider, m.model_name]))))")
        run = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert run.returncode == 0, run.stderr
        return [[tuple(m) for m in found] for found in json.loads(run.stdout)]

    def test_spaces_dots_and_capitals_do_not_matter_and_the_closest_name_is_first(self):
        expected = [("Anthropic", "claude-sonnet-5-6"), ("Databricks", "system.ai.claude-sonnet-5-6")]
        assert self.search("sonnet 5.6", "Claude Sonnet 5.6", "sonnet-5-6") == [expected] * 3

    def test_the_same_model_is_listed_once_per_provider(self):
        both, one = self.search("gpt6.2", "azure sol")
        assert both == [("Azure OpenAI", "gpt-6.2-sol"), ("OpenAI", "gpt-6.2-sol")]
        assert one == [("Azure OpenAI", "gpt-6.2-sol")]

    def test_a_provider_name_lists_its_own_models_first(self):
        groq, openai = self.search("groq", "openai")
        assert groq == [("Groq", "llama-3.1-70b")]
        assert [p for p, _ in openai] == ["OpenAI", "OpenAI", "Azure OpenAI"]

    def test_a_version_number_does_not_match_inside_another_number(self):
        assert ("OpenAI", "gpt-4o-256k") not in self.search("5.6")[0]

    def test_the_small_models_box_narrows_every_search(self):
        """Only a recorded small size counts; a model with no size is left out, whatever its name says."""
        page = (project_root / "static" / "compare" / "index.html").read_text(encoding="utf-8")
        code = page[page.index("let _smallOnly"):page.index("function showChoice(")]
        dashed = next(line for line in page.splitlines() if line.startswith("function dashed("))
        models = json.dumps([
            {"provider": "Host", "model_name": "phi-4", "size": {"billion_parameters": 14.7, "is_small": True}},
            {"provider": "Host", "model_name": "phi-3b-unread", "size": None},
            {"provider": "Host", "model_name": "phi-large", "size": None},
        ])
        script = f"""const _allModels = {models};
{dashed}
{code}
const names = q => findModels(q).map(m => m.model_name);
const before = [names(""), names("phi")];
_smallOnly = true;
console.log(JSON.stringify([...before, names(""), names("phi"), names("large"), fmtSize(_allModels[0].size)]));"""
        run = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert run.returncode == 0, run.stderr
        everything, phi, small, small_phi, large, size = json.loads(run.stdout)
        assert len(everything) == len(phi) == 3
        assert small == small_phi == ["phi-4"] and large == []
        assert size == "14.7 billion parameters"

    def test_empty_text_lists_everything_and_nonsense_lists_nothing(self):
        assert [len(found) for found in self.search("", "  ", "zzz", "??")] == [len(self.MODELS)] * 2 + [0, 0]


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
class TestCompareQuality:
    """The page's own code, run in node: quality scores and the models it opens with."""

    PAGE = (project_root / "static" / "compare" / "index.html").read_text(encoding="utf-8")
    SOURCE = {"name": "Epoch Capabilities Index, Epoch AI", "model": "Model A", "value": 169.33,
              "url": "https://epoch.ai/eci", "as_of": "2026-12-23"}

    def part(self, start, end):
        return self.PAGE[self.PAGE.index(start):self.PAGE.index(end)]

    def run_js(self, script):
        run = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert run.returncode == 0, run.stderr
        return json.loads(run.stdout)

    def note(self, *perfs):
        code = self.part("const day =", "const NONE") + self.part("const hasScore", "function renderSizeSection(")
        return self.run_js(f"{code}{self.part('function qualityNote(', '// One row a test')}"
                           f"\nconsole.log(JSON.stringify(qualityNote({json.dumps(perfs)})))")

    def test_scores_are_shown_with_their_credit_and_link(self):
        html = self.note({"quality_score": None}, {"quality_score": 84.7, "quality_source": self.SOURCE})
        for text in ("Half the", 'href="https://epoch.ai/eci"', "Epoch AI", "Dec 23, 2026", "CC BY 4.0"):
            assert text in html, text

    def test_no_credit_is_claimed_when_no_model_has_a_score(self):
        assert self.note({"quality_score": None}, {}, {"quality_score": 84.7}) == ""

    def test_a_model_without_a_score_says_so(self):
        assert "No score. That does not mean its quality is low." in self.PAGE
        assert "hasScore(p) && p.quality_source ? p.quality_score.toFixed(1)" in self.PAGE

    def test_coding_costs_stay_beside_their_credit(self):
        """One row a test, the lowest and the highest effort level, and never a figure from another test."""
        code = "\n".join([self.part("const day =", "const NONE"), self.part("function renderTaskCostRows(", "// What few visitors"),
                          self.part("const EFFORT_NAMES", "function renderTaskCostSection(")])
        test = json.loads((project_root / "data" / "task_costs.json").read_text(encoding="utf-8"))["tests"][0]
        about = {k: v for k, v in test.items() if k != "results"}
        perf = [{"task_costs": [{**about, "levels": [{"effort": e, **v} for e, v in test["results"][0]["levels"].items()]}]}, {}]
        name, note, cells = self.run_js(f"""const fmtCost = n => "$" + n;
{code}
let got; renderTaskCostRows({json.dumps(perf)}, (...a) => {{ got = a; return ""; }});
console.log(JSON.stringify(got));""")
        assert test["credit"] in note and test["url"] in note and "Compare only within this test" in note
        levels = list(test["results"][0]["levels"].values())
        assert f"${levels[0]['cost_usd']}" in cells[0] and f"${levels[-1]['cost_usd']}" in cells[0]
        assert cells[1] == "<small>Not in this test</small>"

    def opens_with(self, models, slots=3):
        code = self.part("const DEFAULT_MODELS", "// ── Data loading")
        key = next(line for line in self.PAGE.splitlines() if line.startswith("function modelKey("))
        rows = json.dumps([{"provider": p, "model_name": n} for p, n in models])
        return self.run_js(f"""const _allModels = {rows}, _slotCount = {slots}, picked = [];
let compared = false;
const setSlotValue = (i, k) => {{ picked[i] = k; }}, runCompare = () => {{ compared = true; }};
{key}
{code}
preselect();
console.log(JSON.stringify([picked, compared]));""")

    def test_the_page_opens_with_three_makers_own_listings(self):
        listed = [("Azure OpenAI", "gpt-6.2-sol"), ("Google", "gemini-4-neon"), ("OpenAI", "gpt-6.2-sol"),
                  ("Anthropic", "claude-sonnet-5-6")]
        three = ["OpenAI||gpt-6.2-sol", "Anthropic||claude-sonnet-5-6", "Google||gemini-4-neon"]
        assert self.opens_with(listed) == [three, True]
        assert self.opens_with(listed, slots=2) == [three[:2], True]
        assert self.opens_with(listed[:1]) == [[], False]

    def test_the_models_it_opens_with_have_effort_costs(self):
        defaults = self.run_js(self.part("const DEFAULT_MODELS", "function preselect(")
                               + "\nconsole.log(JSON.stringify(DEFAULT_MODELS))")
        doc = json.loads((project_root / "data" / "task_costs.json").read_text(encoding="utf-8"))
        published = {(r["model_name"], r["provider"]) for t in doc["tests"] for r in t["results"]}
        assert len(defaults) == 3 and {tuple(d) for d in defaults} <= published

    def test_the_models_it_opens_with_have_a_quality_score(self):
        from src.services.benchmark_service import quality_source
        for name in ("gpt-6.2-sol", "claude-sonnet-5-6", "gemini-4-neon"):
            assert name in self.PAGE and quality_source(name), name

    def test_figures_are_looked_up_by_provider_and_name(self):
        """Two hosts can list one name with different context windows, so the name alone is not enough."""
        for figures in ("_perfMap", "_useCaseMap"):
            assert f"{figures}[modelKey(m)] = m;" in self.PAGE
            assert f"{figures}[m.model_name]" not in self.PAGE


def test_compare_search_boxes_are_labelled_for_screen_readers():
    page = (project_root / "static" / "compare" / "index.html").read_text(encoding="utf-8")
    for part in ('<label for="sel-${i}">', 'role="combobox"', 'role="listbox"', 'aria-controls="list-${i}"',
                 '"aria-activedescendant"', 'id="search-status" role="status"'):
        assert part in page, part
