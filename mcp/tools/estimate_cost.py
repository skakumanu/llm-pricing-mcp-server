"""MCP Tool: Estimate Cost for a Single Model"""
from typing import Any, Dict, Optional

from mcp.tools._locale import resolve_tool_locale
from mcp.tools._providers import provider_options
from src.services.cost_calculator import (
    check_extras, check_volume, cost_over_time, model_assumptions, rank_offers, shared_assumptions, size_of,
)
from src.services.currency import conversion_metadata, localize_cost
from src.services.pricing_aggregator import PricingAggregatorService


class EstimateCostTool:
    """Tool to estimate cost for a single LLM model."""

    def __init__(self, aggregator: Optional[PricingAggregatorService] = None):
        """Initialize the tool with the pricing service.

        Args:
            aggregator: Shared PricingAggregatorService instance (process-wide
                singleton from ToolManager). Falls back to a fresh instance
                when constructed directly (e.g. in tests), matching prior
                behavior.
        """
        self.service = aggregator or PricingAggregatorService()

    async def execute(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """
        Execute the cost estimation tool.

        Args:
            arguments: Tool arguments containing:
                - model_name: str (required)
                - input_tokens: int (required, >= 0)
                - output_tokens: int (required, >= 0)
                - thinking_tokens: int (optional) — billed as output, beside output_tokens
                - cached_input_tokens: int (optional) — the part of input_tokens that was sent before
                - batch: bool (optional) — a batch job, whose answers come later
                - requests: number (optional) — how many such requests are sent in each period
                - per: str (optional, with requests) — hour, day, week, month or year
                - currency: str (optional) — ISO-4217 code to convert into
                - country: str (optional) — ISO-3166 alpha-2 whose currency to use

        Returns:
            Dictionary with cost estimation results (USD, plus local_cost and
            currency_conversion when a currency/country was given). When several
            providers sell the model, the figures are the cheapest provider's and
            provider_options lists every provider's cost, cheapest first. assumes says in plain
            words what the figures count and leave out. With requests
            and per, over_time holds the cost a day, a month and a year, and answer the
            same in words.
        """
        try:
            model_name = arguments.get("model_name")
            input_tokens = arguments.get("input_tokens")
            output_tokens = arguments.get("output_tokens")

            locale = resolve_tool_locale(arguments)
            if isinstance(locale, dict):
                return locale

            # Validate arguments
            if not model_name:
                return {
                    "success": False,
                    "error": "model_name is required",
                }

            if input_tokens is None or output_tokens is None:
                return {
                    "success": False,
                    "error": "input_tokens and output_tokens are required",
                }

            if input_tokens < 0 or output_tokens < 0:
                return {
                    "success": False,
                    "error": "input_tokens and output_tokens must be non-negative",
                }

            problem = check_extras(arguments) or check_volume(arguments)
            if problem:
                return {"success": False, "error": problem}
            size = size_of(arguments)

            # Find every provider's price for the model
            offers = await self.service.find_model_offers(model_name)

            if not offers:
                return {
                    "success": False,
                    "error": f"Model '{model_name}' not found",
                    "available_models_hint": "Use get_all_pricing tool to see available models",
                }

            ranked = rank_offers(offers, size)
            pricing, token_cost = ranked[0]
            input_cost = token_cost.input_cost
            output_cost = token_cost.output_cost
            total_cost = token_cost.total_cost

            result = {
                "success": True,
                "model_name": pricing.model_name,
                "provider": pricing.provider,
                "input_tokens": input_tokens,
                "output_tokens": output_tokens,
                "input_cost": round(input_cost, 6),
                "output_cost": round(output_cost, 6),
                "total_cost": round(total_cost, 6),
                "thinking_cost": round(token_cost.thinking_cost, 6),
                "assumes": model_assumptions(pricing, size) + shared_assumptions([pricing], size),
                "currency": pricing.currency,
                "breakdown": {
                    "cost_per_input_token": pricing.cost_per_input_token,
                    "cost_per_output_token": pricing.cost_per_output_token,
                },
            }
            if arguments.get("requests") is not None:
                result.update(cost_over_time(
                    [(pricing.model_name, pricing.provider, total_cost)],
                    arguments["requests"], arguments["per"], size,
                ))
            options = provider_options(ranked, locale)
            if options:
                result["provider_options"] = options
            if locale.active:
                result["local_cost"] = localize_cost(input_cost, output_cost, total_cost, locale).model_dump()
                result["currency_conversion"] = conversion_metadata(locale)
            return result
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "error_type": type(e).__name__,
            }
