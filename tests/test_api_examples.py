"""The examples on /api-docs work: each one runs against the app and gives the reply the page shows."""
import html
import io
import json
import re
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.main import app  # noqa: E402
from src.models import pricing as models  # noqa: E402

PAGE = (project_root / "static" / "api-docs" / "index.html").read_text(encoding="utf-8")
SITE = "https://llm-pricing-api.fly.dev"
client = TestClient(app)


def _examples():
    found = []
    for block in re.findall(r'<section class="example".*?</section>', PAGE, re.S):
        tag = re.match(r"<section[^>]*>", block).group(0)
        attributes = dict(re.findall(r'data-(\w+)="([^"]*)"', tag))
        body = re.search(r"data-body='([^']*)'", tag)
        code = {lang: html.unescape(text) for lang, text in
                re.findall(r'<pre data-lang="(\w+)"><code>(.*?)</code></pre>', block, re.S)}
        reply = json.loads(html.unescape(re.search(r"<pre data-reply><code>(.*?)</code></pre>", block, re.S).group(1)))
        found.append({"method": attributes["method"], "path": html.unescape(attributes["path"]),
                      "body": json.loads(body.group(1)) if body else None, "code": code, "reply": reply})
    return found


EXAMPLES = _examples()
each_example = pytest.mark.parametrize("example", EXAMPLES, ids=[e["path"].split("?")[0] for e in EXAMPLES])


def _run(example):
    response = client.request(example["method"], example["path"], json=example["body"])
    assert response.status_code == 200, response.text
    return response.json()


def _has_fields(shown, real, where="reply"):
    """Every field the page shows is in the real reply. Values can differ, because prices change."""
    if isinstance(shown, dict):
        for name, value in shown.items():
            assert name in real, f"{where}.{name} is on the page but not in the reply"
            _has_fields(value, real[name], f"{where}.{name}")
    elif isinstance(shown, list):
        for number, value in enumerate(shown):
            _has_fields(value, real[number], f"{where}[{number}]")


def test_the_page_has_its_examples():
    assert [e["path"].split("?")[0] for e in EXAMPLES] == ["/pick", "/pricing/public", "/cost-estimate/batch"]
    assert all(set(e["code"]) == {"curl", "python", "js"} for e in EXAMPLES)


@each_example
def test_the_shown_reply_has_real_fields(example):
    _has_fields(example["reply"], _run(example))


@each_example
def test_the_models_it_names_are_priced(example):
    for model in _run(example).get("models", []):
        assert model.get("is_available", True)
        assert model.get("input_per_1m_usd", model.get("total_cost")) > 0


@each_example
def test_every_language_asks_the_same(example):
    for lang, code in example["code"].items():
        assert SITE + example["path"] in code, lang
    if example["body"]:
        assert json.loads(re.search(r"-d '(.*)'", example["code"]["curl"]).group(1)) == example["body"]


@each_example
def test_the_python_code_runs(example, monkeypatch, capsys):
    def urlopen(request):
        url = request if isinstance(request, str) else request.full_url
        body = None if isinstance(request, str) else request.data
        response = client.request("POST" if body else "GET", url.removeprefix(SITE), content=body,
                                  headers={"Content-Type": "application/json"} if body else None)
        assert response.status_code == 200, response.text
        return io.BytesIO(response.content)

    monkeypatch.setattr("urllib.request.urlopen", urlopen)
    exec(compile(example["code"]["python"], "example.py", "exec"), {})  # noqa: S102  # nosec B102 - our own page
    assert capsys.readouterr().out.strip()


@pytest.mark.parametrize("path", ["/pricing", "/performance"])
def test_prices_per_million_match_the_price_per_token(path):
    rows = client.get(path + "?provider=anthropic").json()["models"]
    assert rows
    for row in rows:
        assert row["input_per_1m_usd"] == pytest.approx(row["cost_per_input_token"] * 1_000_000, abs=1e-6)
        assert row["output_per_1m_usd"] == pytest.approx(row["cost_per_output_token"] * 1_000_000, abs=1e-6)


def test_a_small_price_keeps_its_decimals():
    assert models.usd_per_1m(7.5e-08) == 0.075  # cost_at_1m_tokens rounds this to whole cents
    assert models.usd_per_1m(1e-07) == 0.1


@pytest.mark.parametrize("model", [
    models.CostEstimateRequest, models.BatchCostEstimateRequest, models.PickRequest, models.RouterRequest,
    models.PricingAlertRequest, models.UsageEventRequest,
])
def test_request_examples_are_valid(model):
    """/api-docs fills these in for you, where it used to say "string" and 0."""
    examples = model.model_json_schema()["examples"]
    assert examples
    for example in examples:
        model.model_validate(example)


def test_value_score_says_that_it_ignores_quality():
    assert "ignores quality" in models.PerformanceMetrics.model_json_schema()["properties"]["value_score"]["description"]
    assert "ignores quality" in PAGE
