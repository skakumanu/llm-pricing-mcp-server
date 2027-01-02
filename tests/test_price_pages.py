"""Links to the provider's own pricing page (v1.107.0): only while the served price is the one read there."""
import json
import re
import shutil
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import AsyncMock
from urllib.parse import urlsplit

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from mcp.tools.get_all_pricing import GetAllPricingTool  # noqa: E402
from src.models.pricing import PricingMetrics  # noqa: E402
from src.services import price_pages as pp  # noqa: E402
from src.services.price_oracle import PriceOracle  # noqa: E402
from src.services.pricing_aggregator import PROVIDER_FILTER_ALIASES  # noqa: E402

DOC = json.loads((project_root / "data" / "price_pages.json").read_text(encoding="utf-8"))
PAGE = DOC["providers"]["Anthropic"]
COMPARE = (project_root / "static" / "compare" / "index.html").read_text(encoding="utf-8")


def _model(name="claude-opus-5-6", provider="Anthropic", price=(4, 20), **kw):
    return PricingMetrics(model_name=name, provider=provider, cost_per_input_token=price[0] / 1e6,
                          cost_per_output_token=price[1] / 1e6, **kw)


def _attached(model, **kw):
    pp.attach_price_pages([model], **kw)
    return model


class TestDataFile:
    @pytest.mark.parametrize("provider", DOC["providers"])
    def test_page_date_and_prices(self, provider):
        page = DOC["providers"][provider]
        url = urlsplit(page["url"])
        assert provider.lower() in PROVIDER_FILTER_ALIASES
        assert url.scheme == "https" and url.netloc and "'" not in page["url"] and '"' not in page["url"]
        assert "litellm" not in page["url"].lower()
        date.fromisoformat(page["read_on"])
        assert page["prices"] and all(len(p) == 2 and min(p) > 0 for p in page["prices"].values())
        for key in ("until", "next", "pages"):
            assert set(page.get(key, {})) <= set(page["prices"]), key
        for other in page.get("pages", {}).values():
            assert other["url"].startswith("https://") and other["url"] != page["url"]
            date.fromisoformat(other["read_on"])


class TestAttach:
    def test_a_price_read_on_the_page_is_linked(self):
        m = _attached(_model())
        assert (m.price_page_url, m.price_page_read_on) == (PAGE["url"], PAGE["read_on"])

    def test_an_open_list_price_can_be_linked_and_keeps_its_kind(self):
        m = _attached(_model(price_source_kind="registry"))
        assert m.price_page_url and m.price_source_kind == "registry"

    @pytest.mark.parametrize("model", [
        _model(price=(4, 21)),                    # the price changed since the page was read
        _model(provider="Amazon Bedrock"),        # another host, even at the same price
        _model("claude-opus-5-6-preview"),
        _model(price_confirmed=False),            # withheld, so there is no price to back up
    ])
    def test_nothing_else_is_linked(self, model):
        assert _attached(model).price_page_url is None

    def test_a_link_goes_away_when_the_price_changes(self):
        m = _attached(_model())
        m.cost_per_input_token = 5 / 1e6
        assert _attached(m).price_page_url is None and m.price_page_read_on is None

    def test_a_price_with_an_end_date_is_linked_until_that_day(self):
        m = _model("gemini-3.8-flash", "Google", (0.75, 3.75))
        assert _attached(m, today=date(2026, 12, 31)).price_page_url
        assert _attached(m, today=date(2027, 1, 1)).price_page_url is None

    def test_a_model_on_another_page_of_its_maker_links_there(self):
        """Google's main price page no longer lists 3.7 Flash; its cloud price page does (v1.124.1)."""
        links = {n: _attached(_model(n, "Google", (1.5, 7.5)), today=date(2027, 1, 1))
                 for n in ("gemini-3.8-flash", "gemini-3.7-flash")}
        page = DOC["providers"]["Google"]
        assert links["gemini-3.8-flash"].price_page_url == page["url"]
        other = page["pages"]["gemini-3.7-flash"]
        assert (links["gemini-3.7-flash"].price_page_url, links["gemini-3.7-flash"].price_page_read_on) == (
            other["url"], other["read_on"])

    @pytest.mark.parametrize("name", ["gemini-3.8-flash", "gemini-3.7-flash", "gemini-3.6-flash"])
    def test_an_announced_price_is_served_from_its_day(self, name):
        """Google doubles all three on 2027-01-01. A withheld model comes back, and the link stays right (v1.124.0)."""
        m = _model(name, "Google", (0.75, 3.75))
        pp.serve_announced_prices([m], today=date(2026, 12, 31))
        assert m.cost_per_input_token == pytest.approx(0.75e-6)
        m.price_confirmed = False
        pp.serve_announced_prices([m], today=date(2027, 1, 1))
        assert (m.cost_per_input_token, m.cost_per_output_token) == (pytest.approx(1.5e-6), pytest.approx(7.5e-6))
        assert m.cost_per_cached_input_token == pytest.approx(0.15e-6) and m.price_confirmed
        assert _attached(m, today=date(2027, 1, 1)).price_page_url

    @pytest.mark.parametrize("registry", [(0.75, 3.75), (1.5, 7.5)])
    def test_a_host_page_price_holds_while_the_registry_is_late(self, registry):
        """DeepInfra doubled 3.7 Flash with Google; the weekly copy of the registry may bring the old price back (v1.124.2)."""
        m = _model("google/gemini-3.7-flash", "DeepInfra", registry, price_source_kind="registry")
        pp.serve_announced_prices([m], today=date(2027, 1, 4))
        assert (m.cost_per_input_token, m.cost_per_output_token) == (pytest.approx(1.5e-6), pytest.approx(7.5e-6))
        assert _attached(m, today=date(2027, 1, 4)).price_page_url == DOC["providers"]["DeepInfra"]["url"]

    def test_an_announced_price_never_brings_back_a_retired_model(self):
        m = _model("gemini-3.8-flash", "Google", (0.75, 3.75), price_confirmed=False)
        m.retired_on = "2027-01-01"
        pp.serve_announced_prices([m], today=date(2027, 1, 2))
        assert not m.price_confirmed

    def test_omitted_from_the_responses_when_none(self):
        plain, linked = _attached(_model("other")), _attached(_model())
        for body in (plain.model_dump(), GetAllPricingTool._serialize_pricing(plain)):
            assert "price_page_url" not in body and "price_page_read_on" not in body
        for body in (linked.model_dump(), GetAllPricingTool._serialize_pricing(linked)):
            assert body["price_page_url"] == PAGE["url"] and body["price_page_read_on"] == PAGE["read_on"]

    def test_missing_or_broken_file_links_nothing(self, monkeypatch, tmp_path):
        from src.config.settings import settings
        bad = tmp_path / "bad.json"
        for text in (None, "{", "[]", '{"providers": {"Anthropic": {"url": "x"}}}'):
            if text is not None:
                bad.write_text(text, encoding="utf-8")
            pp._cache.clear()
            monkeypatch.setattr(settings, "price_pages_path", str(bad))
            assert _attached(_model()).price_page_url is None


class TestPageOutranksTheRegistry:
    """A price read on the provider's own page is served when the registry disagrees (v1.111.0)."""

    MISTRAL = ("@cf/mistral/mistral-7b-instruct-v0.1", "Cloudflare AI")
    READ = date.fromisoformat(DOC["providers"]["Cloudflare AI"]["read_on"])

    def _model(self, price=(0.11, 0.19)):
        return _model(self.MISTRAL[0], self.MISTRAL[1], price)

    @pytest.mark.parametrize("days,price,read", [
        (0, (0.11, 0.19), True), (90, (0.11, 0.19), True),
        (91, (0.11, 0.19), False),      # too long ago: the registry counts again
        (0, (1.923, 1.923), False),     # not the price on the page
    ])
    def test_recently_read(self, days, price, read):
        got = pp.recently_read([self._model(price)], today=self.READ + timedelta(days=days))
        assert got == ({self.MISTRAL} if read else set())

    def _oracle(self):
        oracle = PriceOracle()
        oracle.load_from_dict({"cloudflare/" + self.MISTRAL[0]: {
            "litellm_provider": "cloudflare", "mode": "chat",
            "input_cost_per_token": 1.923e-6, "output_cost_per_token": 1.923e-6}}, "test")
        return oracle

    def test_kept_only_when_read(self):
        m = self._model()
        assert self._oracle().demote_drifted([m], keep={self.MISTRAL}) == [] and m.price_confirmed
        assert len(self._oracle().demote_drifted([m])) == 1 and not m.price_confirmed

    @pytest.mark.asyncio
    async def test_drift_tool_lists_it_apart(self, monkeypatch):
        import mcp.tools.check_price_drift as tool
        monkeypatch.setattr(tool, "get_price_oracle", self._oracle)
        monkeypatch.setattr(tool, "recently_read", lambda models: {self.MISTRAL})
        monkeypatch.setattr(PriceOracle, "load", AsyncMock())
        service = AsyncMock()
        service.get_all_pricing_async.return_value = ([self._model()], [])
        result = await tool.CheckPriceDriftTool(service).execute({})
        assert result["drift_count"] == 0 and result["findings"] == []
        assert [d["model_name"] for d in result["registry_differs_from_provider_page"]] == [self.MISTRAL[0]]


def test_curated_prices_still_match_their_page():
    """A curated price changed without reading the page again would quietly lose its link."""
    from src.services.pricing_aggregator import PROVIDER_SERVICES
    unmatched = []
    for _, service in PROVIDER_SERVICES:
        curated = getattr(service, "STATIC_PRICING", None) or {}
        page = DOC["providers"].get(service().provider_name, {"prices": {}})
        for name, info in curated.items():
            if name in page["prices"] and info.get("price_confirmed", True):
                ours = [info["input"] * 1000, info["output"] * 1000]
                if ours != pytest.approx(page["prices"][name], rel=1e-6):
                    unmatched.append((name, ours))
    assert unmatched == []


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_compare_page_note():
    source = re.search(r"^function priceNote\(m\) \{.*?^\}", COMPARE, re.S | re.M).group(0)

    def note(**m):
        script = f"{source}\nprocess.stdout.write(priceNote({json.dumps(m)}))"
        return subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True).stdout

    base = {"price_confirmed": True, "pricing_model": "per_token", "provider": "OpenAI", "price_as_of": "2026-12-15"}
    linked = note(**base, price_source_kind="provider", price_page_url="https://example.com/p", price_page_read_on="2026-12-26")
    assert linked == ('Price seen on <a href="https://example.com/p" target="_blank" rel="noopener">OpenAI\'s pricing page</a>, '
                      "2026-12-26.")
    assert note(**base, price_source_kind="provider") == (
        "Price from our own list, 2026-12-15. We have not matched it to a provider page.")
    assert "LiteLLM" in note(**base, price_source_kind="registry")
    assert note(**{**base, "price_confirmed": False}) == ""
