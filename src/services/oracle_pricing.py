"""Service for retrieving Oracle OCI Generative AI model pricing data."""
from typing import List, Optional
import logging
from src.models.pricing import PricingMetrics
from src.services.base_provider import BasePricingProvider
from src.config.settings import settings

logger = logging.getLogger(__name__)


class OraclePricingService(BasePricingProvider):
    """Service to fetch and manage Oracle OCI Generative AI model pricing.

    Oracle OCI Generative AI Service provides hosted LLM inference with
    on-demand and provisioned throughput pricing.  Prices below are
    on-demand (pay-as-you-go) rates.
    Source: https://www.oracle.com/cloud/price-list/#generative-ai
    """

    # Oracle OCI Generative AI pricing data (per 1k tokens in USD)
    # Source: https://www.oracle.com/cloud/price-list/#generative-ai
    # Prices last confirmed against the provider's published rates on this date.
    PRICE_AS_OF = "2026-05-10"

    STATIC_PRICING = {
        "meta.llama-3.2-11b-vision-instruct": {
            # v1.73.11: 0.18 -> 2.00 per 1M (registry oci/meta.llama-3.2-11b-vision-instruct).
            "input": 0.002,
            "output": 0.002,
            "price_as_of": "2026-10-25",
            "context_window": 128000,
            "use_cases": [
                "Cost-effective vision", "Document classification",
                "Image tagging", "High-volume multimodal"
            ],
            "strengths": [
                "Affordable vision", "128K context", "OCI integration", "Fast"
            ],
            "best_for": "High-volume, cost-effective multimodal tasks on Oracle OCI",
            "supports_vision": True,
            "supports_function_calling": True,
        },
    }

    def __init__(self, api_key: Optional[str] = None):
        """Initialize the Oracle OCI Generative AI pricing service."""
        super().__init__("Oracle OCI")
        self.api_key = api_key or getattr(settings, 'oracle_api_key', None)
        # OCI uses API key + tenancy-based auth; simple bearer not applicable
        # Live sync is not enabled — static pricing is used directly.

    async def fetch_pricing_data(self) -> List[PricingMetrics]:
        """
        Fetch Oracle OCI Generative AI model pricing data.

        Falls back to curated static pricing if live fetch fails.

        Returns:
            List of PricingMetrics for Oracle OCI models
        """
        try:
            return self._get_static_pricing_data()
        except Exception as e:
            logger.warning(f"Error fetching Oracle OCI pricing data: {e}")
            return self._get_static_pricing_data()

    def _get_static_pricing_data(self) -> List[PricingMetrics]:
        """Get static pricing metrics for Oracle OCI Generative AI models."""
        return [
            self.build_metrics(
                model_name, pricing_info,
                source="Oracle OCI Generative AI Pricing (Static)",
                throughput=100.0,
                latency_ms=500.0,
                provider="Oracle OCI",
            )
            for model_name, pricing_info in self.STATIC_PRICING.items()
        ]

    @staticmethod
    def get_pricing_data() -> List[PricingMetrics]:
        """Synchronous method for backward compatibility."""
        return OraclePricingService()._get_static_pricing_data()
