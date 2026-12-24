"""Tests for the value index: quality per dollar on PricingMetrics."""
import sys
from pathlib import Path

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.models.pricing import PricingMetrics  # noqa: E402


# ---------------------------------------------------------------------------
# quality_score / quality_value_score on PricingMetrics
# ---------------------------------------------------------------------------

def _make_pricing_metric(**kwargs):
    defaults = dict(
        model_name="gpt-4o",
        provider="openai",
        cost_per_input_token=0.005,
        cost_per_output_token=0.015,
    )
    defaults.update(kwargs)
    return PricingMetrics(**defaults)


def test_quality_score_field_defaults_none():
    m = _make_pricing_metric()
    assert m.quality_score is None


def test_quality_value_score_none_when_no_quality():
    m = _make_pricing_metric()
    assert m.quality_value_score is None


def test_quality_value_score_computed():
    m = _make_pricing_metric(quality_score=80.0)
    # avg cost per 1M = (0.005 + 0.015) / 2 * 1_000_000 = 10_000
    # quality_value_score = 80 / 10_000 = 0.008
    assert m.quality_value_score is not None
    assert abs(m.quality_value_score - 0.008) < 1e-6


def test_quality_value_score_higher_for_cheaper_model():
    cheap = _make_pricing_metric(quality_score=70.0, cost_per_input_token=0.0001, cost_per_output_token=0.0002)
    expensive = _make_pricing_metric(quality_score=80.0, cost_per_input_token=0.01, cost_per_output_token=0.03)
    assert cheap.quality_value_score > expensive.quality_value_score
