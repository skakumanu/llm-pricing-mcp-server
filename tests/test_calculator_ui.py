"""Tests for the /calculator static page mount and security middleware behaviour."""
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
from src.main import app  # noqa: E402

client = TestClient(app)


class TestCalculatorPage:
    def test_page_returns_200(self):
        resp = client.get("/calculator/")
        assert resp.status_code == 200

    def test_page_content_type_html(self):
        resp = client.get("/calculator/")
        assert "text/html" in resp.headers["content-type"]

    def test_page_no_auth_required(self):
        resp = client.get("/calculator/", headers={})
        assert resp.status_code == 200

    def test_page_contains_pricing_api_call(self):
        resp = client.get("/calculator/")
        assert "/pricing" in resp.text

    def test_page_contains_model_select(self):
        resp = client.get("/calculator/")
        assert "model-select" in resp.text

    def test_page_contains_input_tokens(self):
        resp = client.get("/calculator/")
        assert "input-tokens" in resp.text

    def test_page_contains_output_tokens(self):
        resp = client.get("/calculator/")
        assert "output-tokens" in resp.text

    def test_page_contains_cost_calculator_heading(self):
        resp = client.get("/calculator/")
        assert "Cost Calculator" in resp.text

    def test_page_contains_preset_buttons(self):
        resp = client.get("/calculator/")
        assert "setPreset" in resp.text

    def test_page_contains_comparison_table(self):
        resp = client.get("/calculator/")
        assert "compare-table" in resp.text

    def test_page_contains_scale_section(self):
        resp = client.get("/calculator/")
        assert "scale" in resp.text.lower()

    def test_page_contains_nav_links(self):
        resp = client.get("/calculator/")
        text = resp.text
        assert 'href="/chat"' in text
        assert 'href="/compare"' in text

    def test_page_contains_sort_function(self):
        resp = client.get("/calculator/")
        assert "sortTable" in resp.text


class TestCalculatorPageSecurityBypass:
    def test_calculator_subpath_bypasses_auth(self):
        import src.main as main_module
        original = main_module.settings.mcp_api_key
        try:
            main_module.settings.mcp_api_key = "secret"
            resp = client.get("/calculator/")
            assert resp.status_code == 200
        finally:
            main_module.settings.mcp_api_key = original

    def test_pricing_endpoint_is_public(self):
        """GET /pricing is in the public bypass list — no auth required."""
        import src.main as main_module
        original = main_module.settings.mcp_api_key
        try:
            main_module.settings.mcp_api_key = "secret"
            resp = client.get("/pricing")  # no key needed
            assert resp.status_code == 200
        finally:
            main_module.settings.mcp_api_key = original


PAGE = (project_root / "static" / "calculator" / "index.html").read_text(encoding="utf-8")


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
class TestRunItYourself:
    """The page's own compareOwn(), run in node: how busy a machine must be to beat a price per use (v1.115.0)."""

    # Rented at $1.00 an hour, 1,000 tokens a second, 500 of them a request: 7,200 requests an hour.
    BASE = {"hourly": 1.0, "running": 0, "speed": 1000, "tokensIn": 1000, "tokensOut": 500,
            "priceIn": 0.2e-6, "priceOut": 0.2e-6, "requests": 0}

    def compare(self, **changes):
        code = PAGE[PAGE.index("function compareOwn("):PAGE.index("function showView(")]
        script = f"{code}\nconsole.log(JSON.stringify(compareOwn({json.dumps({**self.BASE, **changes})})));"
        run = subprocess.run(["node", "-"], input=script, capture_output=True, text=True, encoding="utf-8", timeout=30)
        assert run.returncode == 0, run.stderr
        return json.loads(run.stdout)

    def test_break_even_is_where_both_cost_the_same(self):
        r = self.compare()
        assert r["capacity"] == 7200
        assert r["perRequest"] == pytest.approx(0.0003)
        assert r["wins"] and r["busy"] == pytest.approx(1.0 / (7200 * 0.0003))
        assert r["breakEven"] * r["perRequest"] == pytest.approx(1.0)
        at = self.compare(requests=r["breakEven"])
        assert at["ownHour"] == pytest.approx(at["useHour"])

    def test_a_low_price_per_use_is_never_beaten(self):
        r = self.compare(priceIn=0.02e-6, priceOut=0.04e-6)
        assert not r["wins"]
        assert r["ownFull"] > r["perRequest"]

    def test_electricity_counts_only_for_the_hours_worked(self):
        r = self.compare(hourly=0.1, running=0.08)
        assert r["busy"] == pytest.approx(0.1 / (7200 * 0.0003 - 0.08))
        at = self.compare(hourly=0.1, running=0.08, requests=r["breakEven"])
        assert at["ownHour"] == pytest.approx(at["useHour"])

    def test_electricity_dearer_than_the_price_per_use_never_wins(self):
        r = self.compare(hourly=0, running=5)
        assert not r["wins"] and r["busy"] is None  # Infinity has no JSON form

    def test_more_requests_than_one_machine_can_answer_needs_more_machines(self):
        r = self.compare(requests=15000)
        assert r["machines"] == 3
        assert r["ownHour"] == pytest.approx(3.0) and r["useHour"] == pytest.approx(4.5)


class TestRunItYourselfPage:
    def test_every_box_has_a_label(self):
        view = PAGE[PAGE.index('id="view-own"'):PAGE.index("</main>")]
        boxes = re.findall(r'<(?:input class="form-control"|select class="form-control") id="([^"]+)"', view)
        assert len(boxes) == 12
        for box in boxes:
            assert f'for="{box}"' in view, box

    def test_it_has_an_address_of_its_own_that_the_chat_gives_out(self):
        from agent.react_loop import SYSTEM_PROMPT
        assert 'location.hash === "#run-it-yourself"' in PAGE
        assert "/calculator#run-it-yourself" in SYSTEM_PROMPT

    def test_the_answer_is_called_an_estimate_and_says_what_it_leaves_out(self):
        assert "(estimate)" in PAGE and "Not counted:" in PAGE and "only examples" in PAGE

    def test_nothing_typed_is_sent_anywhere(self):
        script = PAGE[PAGE.index("// Run it yourself\n"):PAGE.index("// Formatters\n")]
        assert not re.search(r"fetch\(|XMLHttpRequest|sendBeacon|localStorage|sessionStorage", script)
