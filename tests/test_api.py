"""Tests for API endpoints."""
from fastapi.testclient import TestClient
from src.main import app

client = TestClient(app)


def test_root_endpoint():
    """Test the root endpoint returns the landing page HTML."""
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    assert "LLM" in response.text or "pricing" in response.text.lower()


def test_pricing_endpoint():
    """Test the pricing endpoint returns model pricing data."""
    response = client.get("/pricing")
    assert response.status_code == 200
    data = response.json()

    assert "models" in data
    assert "total_models" in data
    assert "timestamp" in data
    assert isinstance(data["models"], list)
    assert data["total_models"] > 0
    assert len(data["models"]) == data["total_models"]


def test_pricing_endpoint_with_provider_filter():
    """Test the pricing endpoint with provider filter."""
    # Test OpenAI filter
    response = client.get("/pricing?provider=openai")
    assert response.status_code == 200
    data = response.json()
    assert all(model["provider"] == "OpenAI" for model in data["models"])

    # Test Anthropic filter
    response = client.get("/pricing?provider=anthropic")
    assert response.status_code == 200
    data = response.json()
    assert all(model["provider"] == "Anthropic" for model in data["models"])


def test_data_quality_endpoint():
    """Test the data-quality endpoint returns an aggregate accuracy summary."""
    response = client.get("/data-quality")
    assert response.status_code == 200
    data = response.json()

    for field in (
        "total_models", "confirmed_models", "confirmed_pct",
        "withheld_for_drift", "never_priced", "stale_models", "stale_pct",
        "registry_source", "registry_models", "registry_fetched", "summary",
    ):
        assert field in data, f"missing field: {field}"
    assert data["total_models"] > 0
    assert 0 <= data["confirmed_pct"] <= 100
    assert isinstance(data["summary"], str) and data["summary"]


def test_data_quality_endpoint_is_public():
    """No auth header required — it's a public trust signal, like /pricing."""
    response = client.get("/data-quality")
    assert response.status_code == 200


def test_pricing_model_structure():
    """Test that pricing models have the required fields."""
    response = client.get("/pricing")
    assert response.status_code == 200
    data = response.json()

    if data["models"]:
        model = data["models"][0]
        required_fields = [
            "model_name",
            "provider",
            "cost_per_input_token",
            "cost_per_output_token",
            "last_updated"
        ]
        for field in required_fields:
            assert field in model


def test_health_endpoint():
    """Test the health check endpoint."""
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()

    assert "status" in data
    assert "service" in data
    assert "version" in data
    assert data["status"] == "healthy"


def test_openapi_docs():
    """Test that OpenAPI documentation is available."""
    response = client.get("/docs")
    assert response.status_code == 200

    response = client.get("/openapi.json")
    assert response.status_code == 200


def test_cost_estimate_endpoint():
    """Test the cost estimate endpoint with valid model."""
    # First, get a valid model name from the pricing endpoint
    pricing_response = client.get("/pricing")
    assert pricing_response.status_code == 200
    models = pricing_response.json()["models"]
    assert len(models) > 0

    # Use the first model for cost estimation
    test_model = models[0]["model_name"]

    # Test cost estimation
    request_data = {
        "model_name": test_model,
        "input_tokens": 1000,
        "output_tokens": 500
    }

    response = client.post("/cost-estimate", json=request_data)
    assert response.status_code == 200
    data = response.json()

    # Verify response structure
    assert "model_name" in data
    assert "provider" in data
    assert "input_tokens" in data
    assert "output_tokens" in data
    assert "input_cost" in data
    assert "output_cost" in data
    assert "total_cost" in data
    assert "currency" in data
    assert "timestamp" in data

    # Verify values
    assert data["model_name"] == test_model
    assert data["input_tokens"] == 1000
    assert data["output_tokens"] == 500
    assert data["total_cost"] == data["input_cost"] + data["output_cost"]
    assert data["currency"] == "USD"


def test_cost_estimate_with_zero_tokens():
    """Test cost estimation with zero tokens."""
    pricing_response = client.get("/pricing")
    models = pricing_response.json()["models"]
    test_model = models[0]["model_name"]

    request_data = {
        "model_name": test_model,
        "input_tokens": 0,
        "output_tokens": 0
    }

    response = client.post("/cost-estimate", json=request_data)
    assert response.status_code == 200
    data = response.json()

    assert data["input_cost"] == 0.0
    assert data["output_cost"] == 0.0
    assert data["total_cost"] == 0.0


def test_cost_estimate_nonexistent_model():
    """Test cost estimation with a non-existent model."""
    request_data = {
        "model_name": "nonexistent-model-xyz",
        "input_tokens": 1000,
        "output_tokens": 500
    }

    response = client.post("/cost-estimate", json=request_data)
    assert response.status_code == 404
    data = response.json()
    assert "detail" in data
    assert "not found" in data["detail"].lower()


def test_cost_estimate_case_insensitive():
    """Test that model name matching is case-insensitive."""
    # Get a valid model
    pricing_response = client.get("/pricing")
    models = pricing_response.json()["models"]
    test_model = models[0]["model_name"]

    # Test with uppercase version
    request_data = {
        "model_name": test_model.upper(),
        "input_tokens": 100,
        "output_tokens": 50
    }

    response = client.post("/cost-estimate", json=request_data)
    assert response.status_code == 200
    data = response.json()

    # Should return the original model name from pricing data
    assert data["model_name"].lower() == test_model.lower()


def test_cost_estimate_negative_tokens():
    """Test that negative token counts are rejected."""
    pricing_response = client.get("/pricing")
    models = pricing_response.json()["models"]
    test_model = models[0]["model_name"]

    request_data = {
        "model_name": test_model,
        "input_tokens": -100,
        "output_tokens": 500
    }

    response = client.post("/cost-estimate", json=request_data)
    assert response.status_code == 422  # Validation error


def test_batch_cost_estimate_endpoint():
    """Test the batch cost estimate endpoint."""
    # Get some valid model names
    pricing_response = client.get("/pricing")
    assert pricing_response.status_code == 200
    models = pricing_response.json()["models"]
    assert len(models) >= 2

    # Use first few models for batch estimation
    test_models = [m["model_name"] for m in models[:3]]

    request_data = {
        "model_names": test_models,
        "input_tokens": 1000,
        "output_tokens": 500
    }

    response = client.post("/cost-estimate/batch", json=request_data)
    assert response.status_code == 200
    data = response.json()

    # Verify response structure
    assert "input_tokens" in data
    assert "output_tokens" in data
    assert "models" in data
    assert "cheapest_model" in data
    assert "most_expensive_model" in data
    assert "cost_range" in data
    assert "currency" in data
    assert "timestamp" in data

    # Verify values
    assert data["input_tokens"] == 1000
    assert data["output_tokens"] == 500
    assert len(data["models"]) == len(test_models)
    assert data["currency"] == "USD"

    # Verify cost range
    if data["cost_range"]:
        assert "min" in data["cost_range"]
        assert "max" in data["cost_range"]
        assert data["cost_range"]["min"] <= data["cost_range"]["max"]


def test_batch_cost_estimate_model_comparison():
    """Test that batch estimate properly compares model costs."""
    pricing_response = client.get("/pricing")
    models = pricing_response.json()["models"]
    test_models = [m["model_name"] for m in models[:3]]

    request_data = {
        "model_names": test_models,
        "input_tokens": 1000,
        "output_tokens": 500
    }

    response = client.post("/cost-estimate/batch", json=request_data)
    assert response.status_code == 200
    data = response.json()

    # Verify each model comparison
    for model_comparison in data["models"]:
        assert "model_name" in model_comparison
        assert "provider" in model_comparison
        assert "input_cost" in model_comparison
        assert "output_cost" in model_comparison
        assert "total_cost" in model_comparison
        assert "cost_per_1m_tokens" in model_comparison
        assert "is_available" in model_comparison

        if model_comparison["is_available"]:
            # Total cost should equal sum of input and output costs
            assert abs(
                model_comparison["total_cost"] -
                (model_comparison["input_cost"] + model_comparison["output_cost"])
            ) < 0.0001


def test_batch_cost_estimate_with_nonexistent_model():
    """Test batch estimate with some non-existent models."""
    pricing_response = client.get("/pricing")
    models = pricing_response.json()["models"]
    valid_model = models[0]["model_name"]

    request_data = {
        "model_names": [valid_model, "nonexistent-model-1", "nonexistent-model-2"],
        "input_tokens": 1000,
        "output_tokens": 500
    }

    response = client.post("/cost-estimate/batch", json=request_data)
    assert response.status_code == 200
    data = response.json()

    # Should return all models with availability status
    assert len(data["models"]) == 3

    # Check that unavailable models are marked correctly
    unavailable = [m for m in data["models"] if not m["is_available"]]
    assert len(unavailable) == 2

    for model in unavailable:
        assert "error_message" in model
        assert model["error_message"] is not None


def test_performance_endpoint():
    """Test the performance metrics endpoint."""
    response = client.get("/performance")
    assert response.status_code == 200
    data = response.json()

    # Verify response structure
    assert "models" in data
    assert "total_models" in data
    assert "best_throughput" in data
    assert "lowest_latency" in data
    assert "largest_context" in data
    assert "best_value" in data
    assert "provider_status" in data
    assert "timestamp" in data

    assert isinstance(data["models"], list)
    assert data["total_models"] > 0
    assert len(data["models"]) == data["total_models"]


def test_performance_model_structure():
    """Test that performance models have the required fields."""
    response = client.get("/performance")
    assert response.status_code == 200
    data = response.json()

    if data["models"]:
        model = data["models"][0]
        required_fields = [
            "model_name",
            "provider",
            "cost_per_input_token",
            "cost_per_output_token"
        ]
        for field in required_fields:
            assert field in model

        # Optional fields should exist but may be None
        optional_fields = [
            "throughput",
            "latency_ms",
            "context_window",
            "performance_score",
            "value_score"
        ]
        for field in optional_fields:
            assert field in model


def test_performance_with_provider_filter():
    """Test the performance endpoint with provider filter."""
    response = client.get("/performance?provider=openai")
    assert response.status_code == 200
    data = response.json()

    # All models should be from OpenAI
    assert all(model["provider"] == "OpenAI" for model in data["models"])


def test_performance_with_sorting():
    """Test the performance endpoint with different sort options."""
    # Test sorting by cost
    response = client.get("/performance?sort_by=cost")
    assert response.status_code == 200
    data = response.json()

    # Verify models are sorted by cost (ascending)
    costs = [
        (m["cost_per_input_token"] + m["cost_per_output_token"]) / 2
        for m in data["models"]
    ]
    assert costs == sorted(costs)

    # Test sorting by context_window
    response = client.get("/performance?sort_by=context_window")
    assert response.status_code == 200
    data = response.json()

    # Verify sorting (models without context_window will be at the end)
    context_windows = [m["context_window"] or 0 for m in data["models"]]
    assert context_windows == sorted(context_windows, reverse=True)


def test_performance_never_ranks_estimated_speeds():
    """Every speed is an estimate today, so none may be crowned or reorder the list."""
    default = client.get("/performance").json()
    assert any(m["throughput"] for m in default["models"])
    assert {m["speed_source_kind"] for m in default["models"]} == {"estimate"}
    assert default["best_throughput"] is None and default["lowest_latency"] is None
    names = [(m["provider"], m["model_name"]) for m in default["models"]]
    for sort_by in ("throughput", "latency"):
        ranked = client.get(f"/performance?sort_by={sort_by}").json()["models"]
        assert [(m["provider"], m["model_name"]) for m in ranked] == names


def test_restricted_models_are_labelled_and_never_best():
    data = client.get("/performance").json()
    access = {m["model_name"]: m.get("access") for m in data["models"]}
    assert access["claude-mythos-5-2"]["status"] == "restricted"
    assert access["claude-opus-5-6"]["blocked_topics"]
    for pick in ("best_throughput", "lowest_latency", "largest_context", "best_value", "best_quality_value"):
        assert "mythos" not in (data.get(pick) or "")
    public = {m["model_name"]: m["access"] for m in client.get("/pricing/public").json()["models"]}
    assert public["claude-mythos-5-2"] == "restricted" and public["claude-opus-5-6"] == "open"


def test_performance_score_calculation():
    """Test that performance scores are calculated correctly."""
    response = client.get("/performance")
    assert response.status_code == 200
    data = response.json()

    for model in data["models"]:
        # Only a measured throughput earns a performance score
        if model["throughput"] and model["cost_per_input_token"] > 0:
            if model["speed_source_kind"] == "measured":
                assert model["performance_score"] > 0
            else:
                assert model["performance_score"] is None

        # If model has context_window, it should have a value score
        if model["context_window"] and model["cost_per_input_token"] > 0:
            assert model["value_score"] is not None
            assert model["value_score"] > 0


def test_root_endpoint_includes_new_endpoints():
    """Test that root landing page links to key platform pages."""
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]
    # Landing page should link to main platform areas
    text = response.text
    assert "/pricing" in text or "/calculator" in text or "/chat" in text


def test_models_endpoint():
    """Test the models endpoint returns all available model names."""
    response = client.get("/models")
    assert response.status_code == 200
    data = response.json()

    # Verify response structure
    assert "total_models" in data
    assert "providers" in data
    assert "models_by_provider" in data
    assert "all_models" in data

    # Verify data types
    assert isinstance(data["total_models"], int)
    assert isinstance(data["providers"], list)
    assert isinstance(data["models_by_provider"], dict)
    assert isinstance(data["all_models"], list)

    # Verify consistency
    assert data["total_models"] == len(data["all_models"])
    assert data["total_models"] > 0

    # Verify providers have model lists
    for provider in data["providers"]:
        assert provider in data["models_by_provider"]
        assert isinstance(data["models_by_provider"][provider], list)
        assert len(data["models_by_provider"][provider]) > 0


def test_models_endpoint_with_provider_filter():
    """Test the models endpoint with provider filter."""
    # Test OpenAI filter
    response = client.get("/models?provider=openai")
    assert response.status_code == 200
    data = response.json()

    # Should only have OpenAI provider
    assert len(data["providers"]) == 1
    assert "OpenAI" in data["providers"]

    # Test Anthropic filter
    response = client.get("/models?provider=anthropic")
    assert response.status_code == 200
    data = response.json()

    # Should only have Anthropic provider
    assert len(data["providers"]) == 1
    assert "Anthropic" in data["providers"]


def test_endpoint_methods_are_clear():
    """Test that root landing page is accessible and HTML."""
    response = client.get("/")
    assert response.status_code == 200
    assert "text/html" in response.headers["content-type"]


def test_use_cases_endpoint():
    """Test the use cases endpoint returns use case information for all models."""
    response = client.get("/use-cases")
    assert response.status_code == 200
    data = response.json()

    # Verify response structure
    assert "models" in data
    assert "total_models" in data
    assert "providers" in data
    assert isinstance(data["models"], list)
    assert data["total_models"] > 0
    assert len(data["models"]) == data["total_models"]

    # Verify each model has use case information
    for model in data["models"]:
        assert "model_name" in model
        assert "provider" in model
        assert "best_for" in model
        assert "use_cases" in model
        assert "strengths" in model
        assert "cost_tier" in model
        assert isinstance(model["use_cases"], list)
        assert isinstance(model["strengths"], list)
        assert len(model["use_cases"]) > 0
        assert len(model["strengths"]) > 0


def test_use_cases_with_provider_filter():
    """Test use cases endpoint with provider filter."""
    # Test OpenAI filter
    response = client.get("/use-cases?provider=openai")
    assert response.status_code == 200
    data = response.json()
    assert all(model["provider"] == "OpenAI" for model in data["models"])

    # Verify OpenAI models have proper use cases. gpt-4 itself was retired by
    # OpenAI on 2026-10-23 and removed from the catalogue in v1.74.0; pin a
    # current model instead of a wording-specific strength.
    model_names = [m["model_name"] for m in data["models"]]
    assert "gpt-4o" in model_names

    gpt4o = next(m for m in data["models"] if m["model_name"] == "gpt-4o")
    assert gpt4o["use_cases"] and isinstance(gpt4o["use_cases"], list)
    assert gpt4o["strengths"] and isinstance(gpt4o["strengths"], list)


def test_use_cases_cost_tier():
    """Test that models have appropriate cost tiers."""
    response = client.get("/use-cases")
    assert response.status_code == 200
    data = response.json()

    # Verify cost tiers exist
    cost_tiers = {model["cost_tier"] for model in data["models"]}
    valid_tiers = {"ultra-low", "low", "medium", "high"}
    assert cost_tiers.issubset(valid_tiers)

    # Bands are on the average $/1M tokens: <1.5 ultra-low, <10 low, <40 medium.
    by_name = {m["model_name"]: m["cost_tier"] for m in data["models"]}
    # gpt-4o-mini: $0.15 / $0.60 -> avg $0.375 per 1M
    if "gpt-4o-mini" in by_name:
        assert by_name["gpt-4o-mini"] == "ultra-low"
    # gpt-4o: $2.50 / $10 -> avg $6.25 per 1M. Pre-v1.75.1 this was "ultra-low".
    if "gpt-4o" in by_name:
        assert by_name["gpt-4o"] == "low"
    # claude-opus-4-6: $5 / $25 -> avg $15 per 1M
    if "claude-opus-4-6" in by_name:
        assert by_name["claude-opus-4-6"] == "medium"
    # Every band must be reachable by the current catalogue, or the labels are noise.
    assert {"ultra-low", "low", "high"} <= cost_tiers


def test_use_cases_quick_recommendations():
    """Test that best_for field provides quick recommendations."""
    response = client.get("/use-cases")
    assert response.status_code == 200
    data = response.json()

    # Verify each model has a meaningful best_for recommendation
    for model in data["models"]:
        assert model["best_for"], f"Model {model['model_name']} missing best_for"
        assert len(model["best_for"]) > 10, f"best_for too short for {model['model_name']}"
        # best_for should be a sentence or phrase
        assert not model["best_for"].endswith(",")


def test_use_cases_context_window_included():
    """Test that context window information is included in use cases."""
    response = client.get("/use-cases")
    assert response.status_code == 200
    data = response.json()

    # Find models with known large context windows
    # context_window is Optional on the API contract: a registry-sourced model
    # whose registry record carries no max_input_tokens is returned as null.
    large_context_models = [m for m in data["models"] if (m.get("context_window") or 0) > 100000]
    assert len(large_context_models) > 0, "Should have models with large context windows"

    # Check Gemini 1.5 Pro has 2M context
    gemini_pro = next((m for m in data["models"] if m["model_name"] == "gemini-1.5-pro"), None)
    if gemini_pro:
        assert gemini_pro["context_window"] == 2097152


def test_new_providers_in_pricing():
    """Test that new providers (Google, Cohere, Mistral) are included in pricing."""
    response = client.get("/pricing")
    assert response.status_code == 200
    data = response.json()

    # Get all provider names
    providers = set(model["provider"] for model in data["models"])

    # Check that we now have 5 providers
    assert len(providers) >= 5, f"Expected at least 5 providers, got {len(providers)}: {providers}"

    # Verify each new provider is present
    assert "Google" in providers
    assert "Cohere" in providers
    assert "Mistral AI" in providers

    # Verify we still have the original providers
    assert "OpenAI" in providers
    assert "Anthropic" in providers


def test_google_provider_filter():
    """Test filtering by Google provider."""
    response = client.get("/pricing?provider=google")
    assert response.status_code == 200
    data = response.json()

    # All models should be from Google
    assert all(model["provider"] == "Google" for model in data["models"])

    # Current Gemini models, each with a price. Google shut down 2.5 on
    # Dec 1, 2026, so it is withheld here as in the full list (v1.95.1).
    prices = {model["model_name"]: model["cost_per_input_token"] for model in data["models"]}
    assert prices["gemini-3.5-flash"] > 0 and prices["gemini-helium"] > 0
    assert "gemini-2.5-pro" not in prices


def test_cohere_provider_filter():
    """Test filtering by Cohere provider."""
    response = client.get("/pricing?provider=cohere")
    assert response.status_code == 200
    data = response.json()

    # All models should be from Cohere
    assert all(model["provider"] == "Cohere" for model in data["models"])

    # Should have Command models
    model_names = [model["model_name"] for model in data["models"]]
    assert "command-r-plus" in model_names
    assert "command-r" in model_names


def test_mistral_provider_filter():
    """Test filtering by Mistral provider."""
    response = client.get("/pricing?provider=mistral")
    assert response.status_code == 200
    data = response.json()

    # All models should be from Mistral AI
    assert all(model["provider"] == "Mistral AI" for model in data["models"])

    # Should have Mistral models
    model_names = [model["model_name"] for model in data["models"]]
    assert "mistral-large-latest" in model_names
    assert "mistral-small-latest" in model_names


def test_models_endpoint_includes_new_providers():
    """Test that /models endpoint includes all providers."""
    response = client.get("/models")
    assert response.status_code == 200
    data = response.json()

    # Should have 5 providers
    assert len(data["providers"]) >= 5
    assert "Google" in data["providers"]
    assert "Cohere" in data["providers"]
    assert "Mistral AI" in data["providers"]

    # Verify total model count increased
    assert data["total_models"] >= 20  # At least 20 models across all providers


class _NoOpPriceOracle:
    """Stand-in for PriceOracle that never fills gaps or withholds drift.

    These tests exercise multi-provider cost estimation, not drift detection
    (that's tests/test_price_oracle.py's job) — the real oracle compares
    curated prices against a live-refreshed external registry, so any of
    these hardcoded model names can legitimately start drifting and get
    withheld at any time, making the test flaky for a reason that has
    nothing to do with what it's checking. Neutralizing the oracle here
    keeps the assertions deterministic without touching production behavior.
    """

    async def load(self, force: bool = False) -> None:
        return None

    def fill_missing_prices(self, models):
        return 0

    def demote_drifted(self, models, threshold_pct=None, keep=()):
        return []


def test_cost_estimate_with_new_provider_models(monkeypatch):
    """Test cost estimation with models from new providers."""
    monkeypatch.setattr(
        "src.services.pricing_aggregator.get_price_oracle", lambda: _NoOpPriceOracle()
    )

    # Test with Google model (gemini-1.5-flash was retired; v1.74.0)
    request_data = {
        "model_name": "gemini-2.5-flash",
        "input_tokens": 1000,
        "output_tokens": 500
    }
    response = client.post("/cost-estimate", json=request_data)
    assert response.status_code == 200
    data = response.json()
    assert data["model_name"] == "gemini-2.5-flash"
    assert data["provider"] == "Google"
    assert data["total_cost"] > 0

    # Test with Cohere model
    request_data["model_name"] = "command-r"
    response = client.post("/cost-estimate", json=request_data)
    assert response.status_code == 200
    data = response.json()
    assert data["model_name"] == "command-r"
    assert data["provider"] == "Cohere"

    # Test with Mistral model
    request_data["model_name"] = "mistral-small-latest"
    response = client.post("/cost-estimate", json=request_data)
    assert response.status_code == 200
    data = response.json()
    assert data["model_name"] == "mistral-small-latest"
    assert data["provider"] == "Mistral AI"


def test_batch_cost_estimate_with_mixed_providers(monkeypatch):
    """Test batch cost estimation with models from different providers."""
    monkeypatch.setattr(
        "src.services.pricing_aggregator.get_price_oracle", lambda: _NoOpPriceOracle()
    )

    request_data = {
        "model_names": [
            # Current ids as of v1.74.0; the originals (gpt-4, claude-3-haiku,
            # gemini-1.5-flash) were retired by their providers and removed.
            "gpt-4o",  # OpenAI
            "claude-haiku-4-5-20251001",  # Anthropic
            "gemini-2.5-flash",  # Google
            "command-r",  # Cohere
            "mistral-small-latest"  # Mistral
        ],
        "input_tokens": 1000,
        "output_tokens": 500
    }

    response = client.post("/cost-estimate/batch", json=request_data)
    assert response.status_code == 200
    data = response.json()

    # Should have 5 model comparisons
    assert len(data["models"]) == 5

    # Verify all models are available
    assert all(model["is_available"] for model in data["models"])

    # Verify different providers
    providers = set(model["provider"] for model in data["models"])
    assert len(providers) == 5
    assert "Google" in providers
    assert "Cohere" in providers
    assert "Mistral AI" in providers
