"""Service for retrieving Anthropic model pricing data."""
from typing import List, Optional
import logging
from src.models.pricing import PricingMetrics
from src.services.base_provider import BasePricingProvider
from src.services.data_fetcher import DataFetcher
from src.services.data_sources import PRICING_SOURCES, PERFORMANCE_SOURCES
from src.config.settings import settings

logger = logging.getLogger(__name__)


class AnthropicPricingService(BasePricingProvider):
    """Service to fetch and manage Anthropic model pricing."""

    # Anthropic pricing data (per 1k tokens in USD) - updated from their official pricing page
    # Source: https://www.anthropic.com/api
    # Prices last confirmed against the provider's published rates on this date.
    PRICE_AS_OF = "2026-05-09"

    STATIC_PRICING = {
        # ── Claude 5.0 generation ────────────────────────────────────────────
        # Superseded by the 5.x models the weekly pickup adds from the registry
        # (data/registry_models/anthropic.json). The zeros are deliberate: with
        # price_confirmed=False the price oracle fills the rate from the
        # registry, and the cost-ranking tools skip the model if it cannot.
        "claude-opus-5": {
            "input": 0.0,
            "output": 0.0,
            "price_confirmed": False,
            "context_window": 1000000,
            "use_cases": ["Frontier reasoning", "Complex research", "Advanced coding", "Agentic workflows"],
            "strengths": ["Strong reasoning", "Vision capable", "Function calling", "1M context"],
            "best_for": "Demanding reasoning and agentic work on the first Claude 5 Opus. Newer Opus versions are listed.",
            "supports_vision": True,
            "supports_function_calling": True,
            "supports_json_mode": True,
            "batch_available": True,
        },
        "claude-sonnet-5": {
            "input": 0.0,
            "output": 0.0,
            "price_confirmed": False,
            "context_window": 1000000,
            "use_cases": ["Production applications", "Coding", "Agentic workflows", "High-volume analysis"],
            "strengths": ["Strong capability/cost balance", "Vision capable", "Function calling", "1M context"],
            "best_for": "Everyday production work on the first Claude 5 Sonnet. Newer Sonnet versions are listed.",
            "supports_vision": True,
            "supports_function_calling": True,
            "supports_json_mode": True,
            "batch_available": True,
        },
        "claude-fable-5": {
            "input": 0.0,
            "output": 0.0,
            "price_confirmed": False,
            "context_window": 1000000,
            "use_cases": ["Hardest technical work", "Complex coding", "Research", "Long-running agents"],
            "strengths": ["Frontier capability", "Vision capable", "Function calling", "1M context"],
            "best_for": "The hardest technical work on the first Claude Fable. Newer Fable versions are listed.",
            "supports_vision": True,
            "supports_function_calling": True,
            "supports_json_mode": True,
            "batch_available": True,
        },
        "claude-opus-4-6": {
            "input": 0.005,
            "output": 0.025,
            "price_as_of": "2026-10-27",
            "context_window": 200000,
            "use_cases": ["Frontier reasoning", "Complex research", "Advanced coding", "Agentic workflows"],
            "strengths": ["State-of-the-art intelligence", "Vision capable", "Function calling", "200K context"],
            "best_for": "Most demanding tasks requiring top-tier Claude 4 intelligence",
            "supports_vision": True,
            "supports_function_calling": True,
            "supports_json_mode": True,
            "batch_available": True,
        },
        "claude-sonnet-4-6": {
            "input": 0.003,
            "output": 0.015,
            "price_as_of": "2026-12-15",
            "context_window": 200000,
            "use_cases": ["Advanced coding", "Complex analysis", "Agentic tasks", "Content creation"],
            "strengths": ["High intelligence", "Cost-effective", "Vision + text", "Reliable"],
            "best_for": "Production workloads needing Claude 4 intelligence at Sonnet pricing",
            "supports_vision": True,
            "supports_function_calling": True,
            "supports_json_mode": True,
            "batch_available": True,
        },
        "claude-haiku-4-5-20251001": {
            "input": 0.001,
            "output": 0.005,
            "price_as_of": "2026-10-27",
            "context_window": 200000,
            "use_cases": ["Fast responses", "High-volume processing", "Real-time chat", "Agentic workflows"],
            "strengths": ["Fastest Claude 4 class", "Affordable", "Vision capable", "Function calling"],
            "best_for": "High-speed cost-efficient applications on Claude 4 generation",
            "supports_vision": True,
            "supports_function_calling": True,
            "supports_json_mode": True,
            "batch_available": True,
        },
    }

    def __init__(self, api_key: Optional[str] = None):
        """Initialize the Anthropic pricing service.

        Args:
            api_key: Optional Anthropic API key for authenticated requests
        """
        super().__init__("Anthropic")
        self.api_key = api_key or settings.anthropic_api_key
        self._live_model_api_endpoint = "https://api.anthropic.com/v1/models"
        self._live_model_api_key = self.api_key
        self._live_model_auth_header = "x-api-key"
        self._live_model_extra_headers = {"anthropic-version": "2023-06-01"}

    async def fetch_pricing_data(self) -> List[PricingMetrics]:
        """
        Fetch Anthropic model pricing data.

        This method attempts to fetch live data from:
        1. Anthropic API to get available models
        2. Anthropic pricing website for current pricing

        Falls back to curated static pricing data if live fetch fails.

        Returns:
            List of PricingMetrics for Anthropic models

        Raises:
            Exception: If unable to fetch or parse pricing data
        """
        try:
            # Fetch available models from API (live data)
            models_list = None
            if self.api_key:
                models_list = await DataFetcher.fetch_with_cache(
                    cache_key="anthropic_models",
                    fetch_func=lambda: DataFetcher.fetch_api_models(
                        api_endpoint=PRICING_SOURCES["Anthropic"].api_endpoint,
                        api_key=self.api_key,
                        require_auth=True
                    ),
                    ttl_seconds=PRICING_SOURCES["Anthropic"].cache_ttl_seconds
                )

            # Fetch pricing from website (live data)
            live_pricing_data = await DataFetcher.fetch_with_cache(
                cache_key="anthropic_pricing_web",
                fetch_func=lambda: DataFetcher.fetch_pricing_from_website(
                    url=PRICING_SOURCES["Anthropic"].pricing_url
                ),
                ttl_seconds=PRICING_SOURCES["Anthropic"].cache_ttl_seconds,
                fallback_data=None
            )

            # Fetch performance metrics
            performance_data = await self._fetch_performance_metrics()

            # Build pricing list
            pricing_list = []

            # Use models from API if available, otherwise use static list keys
            models_to_price = models_list if models_list else list(self.STATIC_PRICING.keys())

            for model_name in models_to_price:
                # Try live pricing data first, fall back to static pricing
                if live_pricing_data and model_name in live_pricing_data:
                    pricing_info = live_pricing_data[model_name]
                    input_cost = pricing_info.get("input", 0.0)
                    output_cost = pricing_info.get("output", 0.0)
                    source = "Anthropic Official API"
                elif model_name in self.STATIC_PRICING:
                    pricing_info = self.STATIC_PRICING[model_name]
                    input_cost = pricing_info["input"] / 1000
                    output_cost = pricing_info["output"] / 1000
                    source = "Anthropic Official Pricing (Cached)"
                else:
                    continue

                # Get performance metrics
                metrics = performance_data.get(model_name, {
                    "throughput": 75.0,
                    "latency_ms": 350.0
                })

                # Get metadata from static data if available
                static_info = self.STATIC_PRICING.get(model_name, {})

                pricing_list.append(
                    PricingMetrics(
                        model_name=model_name,
                        provider=self.provider_name,
                        cost_per_input_token=input_cost / 1000 if input_cost >= 1 else input_cost,
                        cost_per_output_token=output_cost / 1000 if output_cost >= 1 else output_cost,
                        context_window=static_info.get("context_window", 200000),
                        currency="USD",
                        unit="per_token",
                        source=source,
                        throughput=metrics.get("throughput", 75.0),
                        latency_ms=metrics.get("latency_ms", 350.0),
                        use_cases=static_info.get("use_cases"),
                        strengths=static_info.get("strengths"),
                        best_for=static_info.get("best_for"),
                        supports_vision=static_info.get("supports_vision", False),
                        supports_function_calling=static_info.get("supports_function_calling", False),
                        supports_json_mode=static_info.get("supports_json_mode", False),
                        batch_available=static_info.get("batch_available", False),
                        is_reasoning_model=static_info.get("is_reasoning_model", False),
                        price_confirmed=static_info.get("price_confirmed", True),
                    )
                )

            if not pricing_list:
                raise Exception("No pricing data available from live sources or cache")

            return pricing_list

        except Exception as e:
            logger.error(f"Error fetching Anthropic pricing: {str(e)}, falling back to static data")
            # Fall back to static pricing
            return self._get_static_pricing_data()

    async def _fetch_performance_metrics(self) -> dict:
        """Fetch live performance metrics from Anthropic status page.

        Uses public status page when no API key available.

        Returns:
            Dict with model names as keys and {throughput, latency_ms} as values
        """
        try:
            perf_source = PERFORMANCE_SOURCES["Anthropic"]
            health_data = await DataFetcher.fetch_with_cache(
                cache_key="anthropic_performance",
                fetch_func=lambda: DataFetcher.check_api_health(
                    endpoint=perf_source.api_endpoint,
                    api_key=self.api_key,
                    public_endpoint=perf_source.public_status_page
                ),
                ttl_seconds=perf_source.cache_ttl_seconds
            )

            if health_data and health_data.get("healthy"):
                latency = health_data.get("latency_ms", 350.0)
                return {
                    model: {
                        "latency_ms": latency,
                        "throughput": max(50.0, 350.0 / latency * 75.0)  # Estimate based on latency
                    }
                    for model in self.STATIC_PRICING.keys()
                }
        except Exception as e:
            logger.warning(f"Failed to fetch Anthropic performance metrics: {str(e)}")

        # Return default estimated metrics
        return {
            model: {"throughput": 75.0, "latency_ms": 350.0}
            for model in self.STATIC_PRICING.keys()
        }

    def _get_static_pricing_data(self) -> List[PricingMetrics]:
        """Get fallback static pricing data when live fetch fails.

        Returns:
            List of PricingMetrics with static data
        """
        return [
            self.build_metrics(
                model_name, pricing_info,
                source="Anthropic Official Pricing (Fallback - Static)",
                throughput=75.0,
                latency_ms=350.0,
            )
            for model_name, pricing_info in self.STATIC_PRICING.items()
        ]

    async def _verify_api_key(self) -> bool:
        """
        Verify that the API key is valid by making a lightweight request.

        Returns:
            True if the API key is valid, False otherwise
        """
        if not self.api_key:
            return False

        try:
            # Anthropic doesn't have a models endpoint, so we'll just check if the key format is valid
            # In a real implementation, you might make a minimal API call
            if not self.api_key.startswith("sk-ant-"):
                return False
            return True
        except Exception:
            # Verification failures are silently ignored
            return False

    @staticmethod
    def get_pricing_data() -> List[PricingMetrics]:
        """
        Synchronous method for backward compatibility.

        Returns:
            List of PricingMetrics for Anthropic models
        """
        return AnthropicPricingService()._get_static_pricing_data()
