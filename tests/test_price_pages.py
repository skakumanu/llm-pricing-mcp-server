"""Links to the provider's own pricing page (v1.107.0): only while the served price is the one read there."""
import json
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from mcp.tools.get_all_pricing import GetAllPricingTool  # noqa: E402
from src.models.pricing import PricingMetrics  # noqa: E402
from src.services import price_pages as pp  # noqa: E402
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
        assert set(page.get("until", {})) <= set(page["prices"])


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
