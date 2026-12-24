"""Every quality score has a published source (v1.96.0): data, matching and the weekly refresh."""
import asyncio
import json
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))
sys.path.insert(0, str(project_root / "scripts"))

import refresh_quality_scores as refresh  # noqa: E402
from mcp.tools.recommend_model import RecommendModelTool  # noqa: E402
from src.models.pricing import PricingMetrics  # noqa: E402
from src.services import benchmark_service as bm  # noqa: E402
from src.services.base_provider import BasePricingProvider  # noqa: E402
from src.services.pricing_aggregator import PricingAggregatorService  # noqa: E402

DOC = json.loads((project_root / "data" / "quality_scores.json").read_text(encoding="utf-8"))
SCORES = DOC["scores"]


def _source_model(name):
    source = bm.quality_source(name)
    return source.model if source else None


def _pm(name, **kw):
    return PricingMetrics(model_name=name, provider="P", cost_per_input_token=1e-06, cost_per_output_token=1e-06, **kw)


class TestData:
    def test_credit_and_license_travel_with_the_data(self):
        assert "Epoch AI" in DOC["source"] and "Epoch AI" in DOC["credit"]
        assert DOC["license"].startswith("CC BY 4.0") and DOC["url"].startswith("https://epoch.ai/")

    def test_the_file_passes_the_refresh_checks(self):
        refresh.validate(SCORES, SCORES)

    def test_no_two_published_names_look_alike(self):
        assert len({bm._key(n) for n in SCORES}) == len(SCORES)

    def test_every_alias_names_a_published_model(self):
        assert [a for a, name in bm.ALIASES.items() if name is not None and name not in SCORES] == []


class TestMatching:
    @pytest.mark.parametrize("name,expected", [
        ("claude-opus-5-6", "Claude Opus 5.6"),
        ("system.ai.claude-opus-5-6", "Claude Opus 5.6"),
        ("anthropic/claude-opus-4.6", "Claude Opus 4.6"),
        ("us.anthropic.claude-haiku-4-5-20251001-v1:0", "Claude Haiku 4.5"),
        ("databricks-gpt-6-3-astra", "GPT-6.3 Astra"),
        ("gpt-5.1-2025-11-13", "GPT-5.1"),
        ("gpt-4o", "GPT-4o (Aug 2024)"),
        ("gpt-4o-2024-11-20", "GPT-4o (Nov 2024)"),
        ("gemini-3-pro-preview", "Gemini 3 Pro"),
        ("databricks-meta-llama-3-3-70b-instruct", "Llama 3.3 70B"),
        ("meta-llama/Meta-Llama-3.1-8B-Instruct-Turbo", "Llama 3.1-8B"),
        ("Qwen/Qwen3.8-Max", "Qwen 3.8 Max"),
        ("deepseek/deepseek-r1-0528", "DeepSeek-R1 (May 2025)"),
        ("google/gemma-3-27b-it", "Gemma 3 27B"),
    ])
    def test_hosts_and_revisions(self, name, expected):
        assert _source_model(name) == expected

    @pytest.mark.parametrize("name", [
        "Sao10K/L3-8B-Lunaris-v1-Turbo",  # "o1" is in the maker's name
        "gpt-4.1-turbo-audio", "gpt-5.1-codex", "o1-pro", "claude-mythos-5-2",
        "gpt-6-astra-healthcare",
        "mistral-large-latest", "mistral/mistral-large",  # the version is not stated
        "openai/gpt-3.5-turbo-instruct", "zai-org/glm-5-turbo", "moonshotai/kimi-k2-0905",
        "deepseek-ai/DeepSeek-R1-Distill-Llama-70B", "meta-llama/Llama-3.2-3B-Instruct",
        "totally-unknown-xyz-model-9999",
    ])
    def test_a_model_never_borrows_another_models_score(self, name):
        assert bm.quality_source(name) is None


class TestScore:
    def test_half_the_index_with_its_source(self):
        model = asyncio.run(bm.enrich_models([_pm("claude-opus-5-6")]))[0]
        assert model.quality_score == bm.to_quality_score(SCORES["Claude Opus 5.6"])
        source = model.quality_source
        assert (source.name, source.url, source.as_of) == (DOC["source"], DOC["url"], DOC["as_of"])
        assert source.value == SCORES["Claude Opus 5.6"]

    @pytest.mark.parametrize("value,expected", [(150, 75.0), (174.7, 87.3), (-4, 0.0), (230, 100.0)])
    def test_scale(self, value, expected):
        assert bm.to_quality_score(value) == pytest.approx(expected, abs=0.06)

    def test_no_source_means_no_score(self):
        model = asyncio.run(bm.enrich_models([_pm("totally-unknown-xyz")]))[0]
        assert model.quality_score is None and "quality_source" not in model.model_dump()
        assert asyncio.run(bm.get_quality_score("totally-unknown-xyz")) is None

    def test_a_score_already_set_is_kept(self):
        assert asyncio.run(bm.enrich_models([_pm("gpt-4o", quality_score=50.0)]))[0].quality_score == 50.0

    def test_a_missing_file_leaves_models_unscored(self, tmp_path, caplog):
        with patch.object(bm, "scores_path", return_value=tmp_path / "none.json"):
            assert bm.quality_source("gpt-4o") is None
        assert "Quality scores unavailable" in caplog.text

    def test_recommend_model_names_the_source(self):
        svc = MagicMock(get_all_pricing_async=AsyncMock(return_value=([_pm("claude-opus-5-6")], [])))
        result = asyncio.run(RecommendModelTool(svc).execute({"description": "Summarize a report"}))
        assert result["recommended"]["quality_source"]["model"] == "Claude Opus 5.6"


@pytest.fixture(scope="module")
def catalogue():
    with patch.object(BasePricingProvider, "_fetch_live_model_ids", new=AsyncMock(return_value=None)):
        models, _ = asyncio.run(PricingAggregatorService().get_all_pricing_async())
    return asyncio.run(bm.enrich_models(models))


def test_the_main_makers_are_covered(catalogue):
    """Mythos is the one family Epoch AI does not rate."""
    unscored = [
        m.model_name for m in catalogue
        if m.provider in ("Anthropic", "OpenAI", "Google") and m.pricing_model == "per_token" and m.quality_score is None
    ]
    assert [n for n in unscored if "mythos" not in n] == []


def test_every_score_in_the_catalogue_has_a_source(catalogue):
    scored = [m for m in catalogue if m.quality_score is not None]
    assert len(scored) > 300 and all(m.quality_source for m in scored)


CSV = "Model,Display name,eci,date\n" + "\n".join(f'"{n}","{n}",{v},2026-01-01' for n, v in SCORES.items())


class TestRefresh:
    def _run(self, tmp_path, text, *args):
        source, out = tmp_path / "eci.csv", tmp_path / "scores.json"
        source.write_text(text, encoding="utf-8")
        if not out.exists():
            out.write_text(json.dumps(DOC), encoding="utf-8")
        before = out.read_text(encoding="utf-8")
        assert refresh.main(["--from-file", str(source), "--out", str(out), "--date", "2027-01-04", *args]) == 0
        after = out.read_text(encoding="utf-8")
        return after != before, json.loads(after)

    def test_a_changed_score_is_written(self, tmp_path, capsys):
        text = CSV.replace(f'"GPT-5.5",{SCORES["GPT-5.5"]}', '"GPT-5.5",162.16')
        text += '\n"New Model 1","New Model 1",171.5,2026-12-30'
        changed, doc = self._run(tmp_path, text, "--apply")
        assert changed and doc["scores"]["GPT-5.5"] == 162.16 and doc["scores"]["New Model 1"] == 171.5
        assert doc["as_of"] == "2027-01-04" and doc["license"] == DOC["license"]
        out = capsys.readouterr().out
        assert "GPT-5.5: 80.1 -> 81.1" in out and "New Model 1: none -> 85.8" in out

    def test_report_only_and_unchanged_write_nothing(self, tmp_path, capsys):
        assert not self._run(tmp_path, CSV + '\n"New Model 1","New Model 1",171.5,x')[0]
        assert not self._run(tmp_path, CSV, "--apply")[0]
        assert "No score changed" in capsys.readouterr().out

    @pytest.mark.parametrize("text,reason", [
        ("", "only 0 models"),
        ("<html>not found</html>", "only 0 models"),
        (CSV.replace('"GPT-5",150.0', '"GPT-5",100.0'), "scale changed"),
        (CSV.replace(f'"GPT-5.5",{SCORES["GPT-5.5"]}', '"GPT-5.5",120.0'), "GPT-5.5 moved"),
        ("\n".join(CSV.split("\n")[:1 + int(len(SCORES) * 0.8)]), "disappeared"),
    ])
    def test_a_bad_download_changes_nothing(self, tmp_path, capsys, text, reason):
        assert not self._run(tmp_path, text, "--apply")[0]
        assert reason in capsys.readouterr().out

    def test_warns_before_the_scale_runs_out(self):
        assert "WARNING" in refresh.describe({"X": 191.0}, {}) and "WARNING" not in refresh.describe({"X": 180.0}, {})


def test_weekly_job_opens_a_pull_request():
    text = (project_root / ".github" / "workflows" / "price-audit.yml").read_text(encoding="utf-8")
    job = text.split("\n  refresh-quality-scores:", 1)[1].split("\n  reconfirm:", 1)[0]
    assert "scripts/refresh_quality_scores.py --apply" in job and "ref: develop" in job and "--base develop" in job
    assert "git add data/quality_scores.json" in job
    report = text.split("\n  report-run:", 1)[1]
    assert "refresh-quality-scores]" not in report and "refresh-quality-scores," in report
    assert '"refresh-quality-scores": $quality' in report
