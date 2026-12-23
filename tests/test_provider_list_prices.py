"""One provider's list carries the same prices as the full list (v1.95.1).

``get_pricing_by_provider_async`` skipped the reference-registry steps, so ``?provider=anthropic``
showed Claude Opus 5 at $0 while the unfiltered list had its real price.
"""
import asyncio
import sys
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.models.pricing import PricingMetrics  # noqa: E402
from src.services import pricing_aggregator as pa  # noqa: E402
from src.services.base_provider import BasePricingProvider, ProviderStatus  # noqa: E402
from src.services.price_oracle import PriceOracle  # noqa: E402


@pytest.fixture(autouse=True)
def _offline():
    """Vendored registry snapshot, no live model lists."""
    with patch.object(BasePricingProvider, "_fetch_live_model_ids", new=AsyncMock(return_value=None)), \
         patch.object(PriceOracle, "_fetch_remote", new=AsyncMock(return_value=None)), \
         patch.object(pa, "get_price_oracle", return_value=PriceOracle()):
        yield


@pytest.fixture(scope="module")
def aggregator():
    return pa.PricingAggregatorService()


def _rows(models):
    return {m.model_name: m.model_dump(exclude={"timestamp", "last_updated"}) for m in models}


@pytest.mark.parametrize("alias,attr", [
    ("anthropic", "anthropic_service"), ("openai", "openai_service"), ("google", "google_service"),
    ("mistral", "mistral_service"), ("deepseek", "deepseek_service"), ("databricks", "databricks_service"),
])
def test_same_models_and_prices_as_the_full_list(aggregator, alias, attr):
    with patch.object(pa.PricingAggregatorService, "_services", lambda self: [getattr(self, attr)]):
        full, _ = asyncio.run(aggregator.get_all_pricing_async())
    one, _ = asyncio.run(aggregator.get_pricing_by_provider_async(alias))
    assert one and _rows(one) == _rows(full)
    assert not [m.model_name for m in one if m.pricing_model == "per_token" and m.cost_per_input_token <= 0]


@pytest.mark.parametrize("name,per_1m_in,per_1m_out", [
    ("claude-opus-5", 5, 25), ("claude-sonnet-5", 2, 10), ("claude-fable-5", 10, 50),
])
def test_first_claude_5_models_have_their_price(aggregator, name, per_1m_in, per_1m_out):
    models, _ = asyncio.run(aggregator.get_pricing_by_provider_async("anthropic"))
    m = next(m for m in models if m.model_name == name)
    assert m.cost_per_input_token * 1e6 == pytest.approx(per_1m_in)
    assert m.cost_per_output_token * 1e6 == pytest.approx(per_1m_out)
    assert m.price_confirmed


def test_a_model_with_no_known_price_is_left_out_unless_asked_for(aggregator):
    unpriced = PricingMetrics(model_name="nobody-prices-this", provider="Anthropic", cost_per_input_token=0.0,
                              cost_per_output_token=0.0, price_confirmed=False)
    fetched = AsyncMock(side_effect=lambda: ([unpriced.model_copy()], ProviderStatus("Anthropic", True)))
    with patch.object(aggregator.anthropic_service, "get_pricing_with_status", new=fetched):
        default, statuses = asyncio.run(aggregator.get_pricing_by_provider_async("anthropic"))
        opted_in, _ = asyncio.run(aggregator.get_pricing_by_provider_async("anthropic", include_unconfirmed=True))
    assert default == [] and statuses[0].is_available
    assert [m.model_name for m in opted_in] == ["nobody-prices-this"]
