"""Service for retrieving Groq model pricing data."""
from typing import List, Optional
import logging
from src.models.pricing import PricingMetrics
from src.services.base_provider import BasePricingProvider
from src.services.data_fetcher import DataFetcher
from src.services.data_sources import PRICING_SOURCES, PERFORMANCE_SOURCES
from src.config.settings import settings

logger = logging.getLogger(__name__)


class GroqPricingService(BasePricingProvider):
    """Service to fetch and manage Groq model pricing."""

    # Groq pricing data (per 1k tokens in USD)
    # Source: https://console.groq.com/docs/models
    # Prices last confirmed against the provider's published rates on this date.
    PRICE_AS_OF = "2026-12-26"

    # Groq's general text models with a public per-token price. Left out on purpose: models it
    # prices on request (Llama 3.1 8B, Llama 3.3 70B, Muse Spark Open, MiniMax M2.7), speech
    # models, and safety classifiers, which would otherwise win on price for work they can't do.
    STATIC_PRICING = {
        "openai/gpt-oss-120b": {
            "input": 0.00033,
            "output": 0.00071,
            "context_window": 131072,
            "use_cases": ["Agents", "Math and coding", "Research", "Multilingual assistants"],
            "strengths": ["Open weights", "Reasoning", "Tool use"],
            "best_for": "Reasoning, coding and agent work on an open-weight model with fast replies",
            "supports_function_calling": True,
            "supports_json_mode": True,
            "is_reasoning_model": True,
        },
        "openai/gpt-oss-20b": {
            "input": 0.00017,
            "output": 0.00036,
            "context_window": 131072,
            "use_cases": ["Low-cost agents", "Coding", "Tool use", "Long documents"],
            "strengths": ["Open weights", "Reasoning", "Low cost"],
            "best_for": "High-volume reasoning and tool use where cost matters most",
            "supports_function_calling": True,
            "supports_json_mode": True,
            "is_reasoning_model": True,
        },
        "qwen/qwen3.8-27b": {
            "input": 0.0008,
            "output": 0.004,
            "context_window": 131072,
            "use_cases": ["Agentic coding", "Image and document understanding", "Math reasoning"],
            "strengths": ["Vision", "Reasoning", "Tool use"],
            "best_for": "Trying out coding agents and image understanding. Groq lists it as a preview, not for production",
            "supports_vision": True,
            "supports_function_calling": True,
            "supports_json_mode": True,
            "is_reasoning_model": True,
        },
    }

    def __init__(self, api_key: Optional[str] = None):
        """Initialize the Groq pricing service.

        Args:
            api_key: Optional Groq API key for authenticated requests
        """
        super().__init__("Groq")
        self.api_key = api_key or getattr(settings, 'groq_api_key', None)
        self._live_model_api_endpoint = "https://api.groq.com/openai/v1/models"
        self._live_model_api_key = self.api_key

    async def fetch_pricing_data(self) -> List[PricingMetrics]:
        """
        Fetch Groq model pricing data.

        This method attempts to fetch live data from:
        1. Groq API to get available models
        2. Groq pricing website for current pricing

        Falls back to curated static pricing data if live fetch fails.

        Returns:
            List of PricingMetrics for Groq models

        Raises:
            Exception: If unable to fetch or parse pricing data
        """
        try:
            # Fetch available models from API (live data)
            if self.api_key:
                _ = await DataFetcher.fetch_with_cache(
                    cache_key="groq_models",
                    fetch_func=lambda: DataFetcher.fetch_api_models(
                        api_endpoint=PRICING_SOURCES["Groq"].api_endpoint,
                        api_key=self.api_key,
                        require_auth=True
                    ),
                    ttl_seconds=PRICING_SOURCES["Groq"].cache_ttl_seconds
                )

            # Fetch pricing from website (live data)
            _ = await DataFetcher.fetch_with_cache(
                cache_key="groq_pricing_web",
                fetch_func=lambda: DataFetcher.fetch_pricing_from_website(
                    url=PRICING_SOURCES["Groq"].pricing_url
                ),
                ttl_seconds=PRICING_SOURCES["Groq"].cache_ttl_seconds,
                fallback_data=None
            )

            # Fetch performance metrics
            performance_data = await self._fetch_performance_metrics()

            # Use static pricing as base (most reliable)
            # TODO: Parse live_pricing_data when available
            pricing_list = self._get_static_pricing_data(performance_data)

            return pricing_list

        except Exception as e:
            logger.warning(f"Error fetching Groq pricing data: {e}")
            # Fall back to static data without performance metrics
            return self._get_static_pricing_data({})

    def _get_static_pricing_data(self, performance_data: dict) -> List[PricingMetrics]:
        """
        Get static pricing metrics with optional performance data.

        Args:
            performance_data: Dictionary of performance metrics by model

        Returns:
            List of PricingMetrics with static pricing data
        """
        pricing_list = []
        for model_name, pricing_info in self.STATIC_PRICING.items():
            perf = performance_data.get(model_name, {})
            pricing_list.append(
                PricingMetrics(
                    model_name=model_name,
                    provider="Groq",
                    cost_per_input_token=pricing_info["input"] / 1000,
                    cost_per_output_token=pricing_info["output"] / 1000,
                    context_window=pricing_info["context_window"],
                    currency="USD",
                    unit="per_token",
                    source="Groq Official Pricing (Static)",
                    throughput=perf.get("throughput", 500.0),  # Groq is known for 500+ tok/s
                    latency_ms=perf.get("latency_ms", 100.0),  # Very low latency
                    use_cases=pricing_info.get("use_cases", []),
                    strengths=pricing_info.get("strengths", []),
                    best_for=pricing_info.get("best_for", ""),
                    supports_vision=pricing_info.get("supports_vision", False),
                    supports_function_calling=pricing_info.get("supports_function_calling", False),
                    supports_json_mode=pricing_info.get("supports_json_mode", False),
                    batch_available=pricing_info.get("batch_available", False),
                    is_reasoning_model=pricing_info.get("is_reasoning_model", False),
                    price_confirmed=pricing_info.get("price_confirmed", True),
                )
            )
        return pricing_list

    async def _fetch_performance_metrics(self) -> dict:
        """
        Fetch performance metrics for Groq models.

        Returns:
            Dictionary mapping model names to performance data
        """
        try:
            health_data = await DataFetcher.fetch_with_cache(
                cache_key="groq_performance",
                fetch_func=lambda: DataFetcher.check_api_health(
                    endpoint=PERFORMANCE_SOURCES["Groq"].public_status_page,
                    api_key=None  # Public status page, no auth needed
                ),
                ttl_seconds=PERFORMANCE_SOURCES["Groq"].cache_ttl_seconds,
                fallback_data={"status": "unknown", "latency_ms": None}
            )

            latency = health_data.get("latency_ms", 100.0)

            # Groq is known for extremely fast inference
            # Default: 500 tok/s, adjusted by latency
            performance_dict = {}
            for model_name in self.STATIC_PRICING.keys():
                performance_dict[model_name] = {
                    "throughput": 500.0 if latency and latency < 200 else 400.0,
                    "latency_ms": latency if latency else 100.0
                }

            return performance_dict

        except Exception as e:
            logger.warning(f"Error fetching Groq performance metrics: {e}")
            return {}

    @staticmethod
    def get_pricing_data() -> List[PricingMetrics]:
        """Synchronous method for backward compatibility.

        Returns:
            List of PricingMetrics for Groq models
        """
        return GroqPricingService()._get_static_pricing_data({})
