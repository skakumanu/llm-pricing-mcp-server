"""The front page and the homepage only promise what the service does (v1.99.4)."""
import json
import re
import sys
from pathlib import Path
from types import SimpleNamespace

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.services.cost_calculator import compute_usage_cost  # noqa: E402
from src.services.usage_tracker import summarize_tasks  # noqa: E402

README = (project_root / "README.md").read_text(encoding="utf-8")
LANDING = (project_root / "static" / "landing" / "index.html").read_text(encoding="utf-8")
CHART = "docs/images/cost-per-finished-task.svg"

# The prices the README names, and its made-up usage: effort, input tokens, output tokens, finished out of 10.
PRICE = SimpleNamespace(cost_per_input_token=2e-6, cost_per_output_token=10e-6, cost_per_cached_input_token=None)
SAMPLE = (("medium", 300_000, 20_000, 5), ("high", 360_000, 36_000, 9))


def _sample_tasks():
    spend, marks = [], []
    for effort, tokens_in, tokens_out, finished in SAMPLE:
        cost = compute_usage_cost(PRICE, tokens_in, tokens_out)
        for n in range(10):
            task = {"org_id": "sample", "session_id": f"{effort}-{n}"}
            spend.append({**task, "model_name": "claude-sonnet-5-6", "effort": effort,
                          "cost_usd": cost, "is_estimated": 0})
            marks.append({**task, "task_finished": n < finished})
    return summarize_tasks(spend, marks)


def test_readme_sample_is_what_the_service_would_answer():
    shown = re.search(r"<!-- sample:[^>]*-->\n```json\n(.*?)```", README, re.S)
    assert json.loads(shown.group(1)) == {"tasks": _sample_tasks()}
    assert "The usage is made up" in README


def test_chart_shows_the_sample_and_says_it_is_one():
    chart = (project_root / CHART).read_text(encoding="utf-8")
    assert f"]({CHART})" in README and "Sample data" in chart
    per_attempt = [compute_usage_cost(PRICE, i, o) for _, i, o, _ in SAMPLE]
    per_task = [row["cost_per_finished_task_usd"] for row in _sample_tasks()["by_model"]]
    for cost in per_attempt + per_task:
        assert f">${cost:.2f}</text>" in chart


def test_no_page_claims_that_every_price_is_checked_with_its_provider():
    for page in (README, LANDING):
        assert not re.search(r"every (curated )?price (is )?checked", page)
        assert "LiteLLM's open price list" in page
    assert 'href="/data-quality"' in LANDING
