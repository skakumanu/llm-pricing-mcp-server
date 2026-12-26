"""Tests for scripts/check_newest_models.py — the weekly newest-model check (v1.92.0)."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))
sys.path.insert(0, str(project_root / "scripts"))

import check_newest_models as check  # noqa: E402
from src.services.base_provider import BasePricingProvider  # noqa: E402
from src.services.price_oracle import reset_price_oracle  # noqa: E402


@pytest.fixture(autouse=True)
def _isolate_oracle():
    reset_price_oracle()
    yield
    reset_price_oracle()


@pytest.mark.parametrize("name,expected", [
    ("claude-opus-5-6", ("claude-opus", (5.0, 6.0))),
    ("claude-opus-4-5-20251101", ("claude-opus", (4.0, 5.0))),
    ("gemini-3.5-flash-lite", ("gemini-flash-lite", (3.5,))),
    ("gemini-3.1-pro-preview", ("gemini-pro", (3.1,))),
    ("gpt-6.3-astra", ("gpt-astra", (6.3,))),
    ("gemini-helium", ("gemini-helium", ())),
])
def test_family_and_version(name, expected):
    assert check.family_and_version(name) == expected


class TestMissingNewest:
    def test_newer_version_of_a_listed_family_is_missing(self):
        assert check.missing_newest(["claude-opus-5-5"], ["claude-opus-5-6"]) == ["claude-opus-5-6"]

    def test_a_point_release_is_newer_than_its_base(self):
        assert check.missing_newest(["claude-opus-5"], ["claude-opus-5-5"]) == ["claude-opus-5-5"]

    def test_older_versions_are_not_reported(self):
        assert check.missing_newest(["claude-opus-5-6"], ["claude-opus-5", "claude-opus-4-8"]) == []

    def test_only_the_newest_of_several_is_reported(self):
        assert check.missing_newest(["gemini-3.6-flash"], ["gemini-3.7-flash", "gemini-3.8-flash"]) == ["gemini-3.8-flash"]

    def test_a_new_family_is_missing(self):
        assert check.missing_newest(["gemini-helium"], ["gemini-4-neon"]) == ["gemini-4-neon"]

    def test_dotted_versions_compare_as_decimals(self):
        assert check.missing_newest(["grok-4.7"], ["grok-4.20"]) == []

    def test_moving_aliases_are_ignored(self):
        assert check.missing_newest([], ["gemini-flash-latest"]) == []


def _registry(tmp_path, *names):
    raw = {n: {"mode": "chat", "litellm_provider": "anthropic", "input_cost_per_token": 4e-06,
               "output_cost_per_token": 2e-05, "max_input_tokens": 1000000} for n in names}
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    return str(path)


class _Claude(BasePricingProvider):
    PRICE_AS_OF = "2026-12-23"
    STATIC_PRICING = {"claude-opus-5-5": {"input": 0.004, "output": 0.02}}

    def __init__(self):
        super().__init__("Anthropic")

    async def fetch_pricing_data(self):
        return [self.build_metrics(n, i, source="Static") for n, i in self.STATIC_PRICING.items()]


def _run(tmp_path, *names, **kw):
    return check.run(registry=_registry(tmp_path, *names), services=[_Claude()],
                     out_dir=str(tmp_path / "out"), **kw)


class TestRun:
    def test_required_maker_reports_the_gap_and_writes_nothing(self, tmp_path):
        result = _run(tmp_path, "claude-opus-5-5", "claude-opus-5-6", required=["Anthropic"], reported=[])
        assert result["missing"] == {"Anthropic": ["claude-opus-5-6"]}
        assert "MISSING claude-opus-5-6" in check.render(result)
        assert not (tmp_path / "out").exists()

    def test_reported_maker_is_a_warning_only(self, tmp_path):
        result = _run(tmp_path, "claude-opus-5-5", "claude-opus-5-6", required=[], reported=["Anthropic"])
        assert result["missing"] == {} and result["warnings"] == {"Anthropic": ["claude-opus-5-6"]}
        assert "MISSING" not in check.render(result)

    def test_up_to_date(self, tmp_path):
        result = _run(tmp_path, "claude-opus-5-5", required=["Anthropic"], reported=[])
        assert result["missing"] == {"Anthropic": []} and "up to date" in check.render(result)


def _cli(registry):
    return subprocess.run(
        [sys.executable, str(project_root / "scripts" / "check_newest_models.py"), "--registry", registry],
        capture_output=True, text=True, cwd=str(project_root), timeout=300,
    )


class TestExitStatus:
    """What the workflow job turns red or green on, against the real catalogue."""

    def test_missing_model_exits_1_and_an_unusable_registry_exits_2(self, tmp_path):
        raw = json.loads((project_root / "data" / "model_prices_snapshot.json").read_text(encoding="utf-8"))
        raw["claude-opus-99"] = dict(raw["claude-opus-5-6"])
        ahead = tmp_path / "ahead.json"
        ahead.write_text(json.dumps(raw), encoding="utf-8")
        proc = _cli(str(ahead))
        assert proc.returncode == 1, proc.stderr[-2000:]
        assert "claude-opus-99" in proc.stdout

        broken = tmp_path / "broken.json"
        broken.write_text("{}", encoding="utf-8")
        assert _cli(str(broken)).returncode == 2


def test_the_weekly_update_checks_the_catalogue_it_offers(tmp_path, monkeypatch):
    """Against this week's registry download, on top of the models the update just added."""
    import weekly_price_update as weekly
    seen = {}
    monkeypatch.setattr(check, "run", lambda **kw: seen.update(kw) or {
        "date": kw["date"], "missing": {"Anthropic": ["claude-opus-99"]}, "warnings": {}, "stale_access": []})
    monkeypatch.setattr("asyncio.run", lambda coro: coro.close() or {"success": False, "error": "not under test"})
    (tmp_path / "registry.json").write_text("{}", encoding="utf-8")
    data = weekly.judge(tmp_path, "2026-12-28")
    assert seen == {"registry": str(tmp_path / "registry.json"), "date": "2026-12-28"}
    assert data["missing_newest"] == [{"provider": "Anthropic", "model": "claude-opus-99"}]
