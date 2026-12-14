"""Tests for pricing services."""
import pytest
from src.services.openai_pricing import OpenAIPricingService
from src.services.anthropic_pricing import AnthropicPricingService
from src.services.pricing_aggregator import PricingAggregatorService


def test_openai_pricing_service():
    """Test OpenAI pricing service returns data."""
    service = OpenAIPricingService()
    pricing_data = service.get_pricing_data()

    assert len(pricing_data) > 0
    assert all(model.provider == "OpenAI" for model in pricing_data)
    # Unconfirmed-price models hold a 0.0 placeholder by design; assert the rate
    # invariant only over models that claim a confirmed price.
    priced = [m for m in pricing_data if m.price_confirmed]
    assert priced, "at least one model should have a confirmed price"
    assert all(model.cost_per_input_token > 0 for model in priced)
    assert all(model.cost_per_output_token > 0 for model in priced)


def test_anthropic_pricing_service():
    """Test Anthropic pricing service returns data."""
    service = AnthropicPricingService()
    pricing_data = service.get_pricing_data()

    assert len(pricing_data) > 0
    assert all(model.provider == "Anthropic" for model in pricing_data)
    # Only models with a confirmed price carry a real rate. Models listed with
    # price_confirmed=False are awaiting verification and hold a 0.0 placeholder.
    priced = [m for m in pricing_data if m.price_confirmed]
    assert priced, "at least one Anthropic model should have a confirmed price"
    assert all(model.cost_per_input_token > 0 for model in priced)
    assert all(model.cost_per_output_token > 0 for model in priced)
    assert all(m.cost_per_input_token == 0 for m in pricing_data if not m.price_confirmed)


def test_pricing_aggregator_all_pricing():
    """Test pricing aggregator returns all pricing data."""
    aggregator = PricingAggregatorService()
    all_pricing = aggregator.get_all_pricing()

    assert len(all_pricing) > 0

    # Should have both OpenAI and Anthropic models
    providers = set(model.provider for model in all_pricing)
    assert "OpenAI" in providers
    assert "Anthropic" in providers


def test_pricing_aggregator_by_provider():
    """Test pricing aggregator filtering by provider."""
    aggregator = PricingAggregatorService()

    # Test OpenAI filter
    openai_pricing = aggregator.get_pricing_by_provider("openai")
    assert len(openai_pricing) > 0
    assert all(model.provider == "OpenAI" for model in openai_pricing)

    # Test Anthropic filter
    anthropic_pricing = aggregator.get_pricing_by_provider("anthropic")
    assert len(anthropic_pricing) > 0
    assert all(model.provider == "Anthropic" for model in anthropic_pricing)

    # Test case insensitivity
    openai_pricing_upper = aggregator.get_pricing_by_provider("OPENAI")
    assert len(openai_pricing_upper) == len(openai_pricing)


def test_pricing_aggregator_invalid_provider():
    """Test pricing aggregator with invalid provider."""
    aggregator = PricingAggregatorService()
    invalid_pricing = aggregator.get_pricing_by_provider("invalid_provider")

    assert len(invalid_pricing) == 0


@pytest.mark.asyncio
async def test_find_model_pricing():
    """Test finding pricing for a specific model."""
    aggregator = PricingAggregatorService()

    # Pick a model the oracle actually serves. The sync get_all_pricing() can
    # lead with an entry withheld for drift or retirement (e.g. a retired gpt-5),
    # which find_model_pricing correctly resolves to None; the servable set from
    # get_all_pricing_async() is what callers actually see.
    served, _ = await aggregator.get_all_pricing_async()
    priced = [m for m in served if m.cost_per_input_token > 0 and m.cost_per_output_token > 0]
    assert priced, "no servable priced model found"
    test_model = priced[0].model_name

    found_pricing = await aggregator.find_model_pricing(test_model)

    assert found_pricing is not None
    assert found_pricing.model_name == test_model
    assert found_pricing.cost_per_input_token > 0
    assert found_pricing.cost_per_output_token > 0


@pytest.mark.asyncio
async def test_find_model_pricing_case_insensitive():
    """Test that model finding is case-insensitive."""
    aggregator = PricingAggregatorService()

    # Pick a model the oracle actually serves (see test_find_model_pricing).
    served, _ = await aggregator.get_all_pricing_async()
    priced = [m for m in served if m.cost_per_input_token > 0 and m.cost_per_output_token > 0]
    assert priced, "no servable priced model found"
    test_model = priced[0].model_name

    # Test with uppercase
    found_pricing = await aggregator.find_model_pricing(test_model.upper())
    assert found_pricing is not None

    # Test with lowercase
    found_pricing = await aggregator.find_model_pricing(test_model.lower())
    assert found_pricing is not None


@pytest.mark.asyncio
async def test_find_model_pricing_nonexistent():
    """Test finding pricing for a non-existent model."""
    aggregator = PricingAggregatorService()

    found_pricing = await aggregator.find_model_pricing("nonexistent-model-xyz")
    assert found_pricing is None
