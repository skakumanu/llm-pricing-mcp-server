"""MCP Tool: Get All Pricing Data"""
from typing import Any, Dict, List, Optional

from mcp.tools._locale import resolve_tool_locale
from src.services.currency import LocaleContext, conversion_metadata, convert, local_prices_for
from src.services.model_access import is_restricted
from src.services.model_sizes import parse_max_size, within_size
from src.services.pricing_aggregator import PROVIDER_FILTER_ALIASES, PricingAggregatorService

DETAIL_SHORT = "short"
DETAIL_FULL = "full"
DETAIL_LEVELS = (DETAIL_SHORT, DETAIL_FULL)
# v1.109.0: the full answer passed 800,000 characters, several times what an AI assistant accepts
# from one tool call (Claude Code: 25,000 tokens by default), so it has to be asked for.
DEFAULT_DETAIL = DETAIL_SHORT

STALE_MARK = " *"
SIZE_NOTE = "Models without a recorded size are left out; that does not mean they are large."


def _same_provider(name: str, wanted: str) -> bool:
    """True when *wanted* is this provider's name, or one of the short forms GET /pricing accepts."""
    name, wanted = name.lower(), wanted.lower()
    if name == wanted:
        return True
    service = PROVIDER_FILTER_ALIASES.get(wanted)
    return service is not None and service == PROVIDER_FILTER_ALIASES.get(name)


def _narrow(models: List[Any], provider: str, contains: str, max_size: Optional[float] = None) -> List[Any]:
    if provider:
        models = [m for m in models if _same_provider(m.provider, provider)]
    if contains:
        models = [m for m in models if contains.lower() in m.model_name.lower()]
    if max_size is not None:
        models = [m for m in models if within_size(m, max_size)]
    return models


def _amount(value: float) -> str:
    """A price without trailing zeros or an exponent: 0.15, 5, 1250000."""
    return f"{value:.6f}".rstrip("0").rstrip(".")


def _short_answer(models: List[Any], statuses: List[Any], locale: LocaleContext) -> Dict[str, Any]:
    """Every model's price in about 45 characters, grouped by provider.

    Coding-tool plans (Cursor, Copilot, ...) are paid per month and carry no real per-token price,
    so they are named without one. A price is never cut from the list to save room.
    """
    prices: Dict[str, Dict[str, str]] = {}
    plans: Dict[str, List[str]] = {}
    any_stale = False
    for m in models:
        if m.pricing_model == "subscription":
            plans.setdefault(m.provider, []).append(m.model_name)
            continue
        pair = [m.cost_per_input_token * 1_000_000, m.cost_per_output_token * 1_000_000]
        if locale.active:
            pair = [round(convert(v, locale), 4) for v in pair]
        any_stale = any_stale or bool(m.price_is_stale)
        prices.setdefault(m.provider, {})[m.model_name] = (
            " / ".join(_amount(v) for v in pair) + (STALE_MARK if m.price_is_stale else "")
        )

    result: Dict[str, Any] = {
        "success": True,
        "detail": DETAIL_SHORT,
        "total_models": len(models),
        "unit": f"{locale.currency if locale.active else 'USD'} per 1M tokens, input / output",
        "prices": prices,
    }
    if any_stale:
        result["stale_mark"] = "* = this price has not been checked recently"
    restricted = sorted({m.model_name for m in models if is_restricted(m)})
    if restricted:
        result["approved_organizations_only"] = restricted
    if plans:
        result["monthly_plans"] = plans
        result["monthly_plans_note"] = "Paid per month, not per token. Call get_ide_pricing for their prices."
    unavailable = [s.provider_name for s in statuses if not s.is_available]
    if unavailable:
        result["providers_unavailable"] = unavailable
    if locale.active:
        result["currency_conversion"] = conversion_metadata(locale)
    result["more"] = (
        "Pass detail='full' with provider or model_contains for cached prices, context window, "
        "speed, use cases, price source and date."
    )
    result["timestamp"] = str(models[0].last_updated) if models else None
    return result


class GetAllPricingTool:
    """Tool to fetch pricing data from all providers."""

    def __init__(self, aggregator: Optional[PricingAggregatorService] = None):
        """Initialize the tool with the pricing service."""
        self.service = aggregator or PricingAggregatorService()

    async def execute(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """
        Execute the get all pricing tool.

        Args:
            arguments: Tool arguments:
                - detail: str (optional) — "short" (default): every model's input and output
                  price; "full": every field of every model, as before v1.109.0
                - provider: str (optional) — only this provider
                - model_contains: str (optional) — only models whose name contains this text
                - max_size_billion: number (optional) — only models recorded at this size or smaller
                - currency: str (optional) — ISO-4217 code to convert into
                - country: str (optional) — ISO-3166 alpha-2 whose currency to use
              Currency and country omitted -> exactly the USD-only output.

        Returns:
            Dictionary with pricing data and provider status
        """
        try:
            detail = str(arguments.get("detail") or DEFAULT_DETAIL).strip().lower()
            if detail not in DETAIL_LEVELS:
                return {
                    "success": False,
                    "error": f"Unknown detail '{detail}'. Use one of: {', '.join(DETAIL_LEVELS)}",
                    "error_type": "invalid_detail",
                }
            try:
                max_size = parse_max_size(arguments.get("max_size_billion"))
            except (TypeError, ValueError) as e:
                return {"success": False, "error": str(e), "error_type": "invalid_max_size_billion"}
            locale = resolve_tool_locale(arguments)
            if isinstance(locale, dict):
                return locale

            # Fetch pricing data asynchronously
            catalogue, provider_statuses = await self.service.get_all_pricing_async()
            provider = str(arguments.get("provider") or "").strip()
            contains = str(arguments.get("model_contains") or "").strip()
            pricing_data = _narrow(catalogue, provider, contains, max_size)
            note = None
            if not pricing_data and (provider or contains or max_size is not None):
                note = "No model matches. Providers: " + ", ".join(sorted({p.provider for p in catalogue}))

            if detail == DETAIL_SHORT:
                result = _short_answer(pricing_data, provider_statuses, locale)
                if max_size is not None:
                    result["billion_parameters"] = {m.model_name: m.size.billion_parameters for m in pricing_data}
                    result["size_note"] = SIZE_NOTE
                if note:
                    result["note"] = note
                return result

            # Convert to JSON-serializable format
            models = [self._serialize_pricing(p) for p in pricing_data]
            if locale.active:
                for row, pricing in zip(models, pricing_data):
                    row["local_prices"] = local_prices_for(pricing, locale).model_dump()
            result = {
                "success": True,
                "total_models": len(pricing_data),
                "models": models,
                "providers": [self._serialize_status(s) for s in provider_statuses],
                "timestamp": str(pricing_data[0].last_updated) if pricing_data else None,
            }
            if locale.active:
                result["currency_conversion"] = conversion_metadata(locale)
            if max_size is not None:
                result["size_note"] = SIZE_NOTE
            if note:
                result["note"] = note
            return result
        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "error_type": type(e).__name__,
            }

    @staticmethod
    def _serialize_pricing(pricing) -> Dict[str, Any]:
        """Convert PricingMetrics to JSON-serializable dict."""
        return {
            # Who can use the model and what its maker blocks; absent when not recorded
            **({"access": pricing.access.model_dump()} if pricing.access else {}),
            # Total parameters; absent when not recorded
            **({"size": pricing.size.model_dump()} if pricing.size else {}),
            "model_name": pricing.model_name,
            "provider": pricing.provider,
            "cost_per_input_token": pricing.cost_per_input_token,
            "cost_per_output_token": pricing.cost_per_output_token,
            "cost_per_cached_input_token": pricing.cost_per_cached_input_token,
            "throughput": pricing.throughput,
            "latency_ms": pricing.latency_ms,
            "speed_source_kind": pricing.speed_source_kind,
            "context_window": pricing.context_window,
            "currency": pricing.currency,
            "unit": pricing.unit,
            "use_cases": pricing.use_cases,
            "strengths": pricing.strengths,
            "best_for": pricing.best_for,
            "cost_at_10k_tokens": {
                "input_cost": pricing.cost_at_10k_tokens.input_cost,
                "output_cost": pricing.cost_at_10k_tokens.output_cost,
                "total_cost": pricing.cost_at_10k_tokens.total_cost,
            },
            "cost_at_100k_tokens": {
                "input_cost": pricing.cost_at_100k_tokens.input_cost,
                "output_cost": pricing.cost_at_100k_tokens.output_cost,
                "total_cost": pricing.cost_at_100k_tokens.total_cost,
            },
            "cost_at_1m_tokens": {
                "input_cost": pricing.cost_at_1m_tokens.input_cost,
                "output_cost": pricing.cost_at_1m_tokens.output_cost,
                "total_cost": pricing.cost_at_1m_tokens.total_cost,
            },
            "estimated_time_1m_tokens": pricing.estimated_time_1m_tokens,
            # Provenance (v1.75.0): where the number came from and how fresh it
            # is, so a caller can tell a provider-confirmed price from one taken
            # from the reference registry without a second call.
            "source": pricing.source,
            "price_as_of": pricing.price_as_of,
            "price_is_stale": pricing.price_is_stale,
            "price_confirmed": pricing.price_confirmed,
            "price_source_kind": pricing.price_source_kind,
            "registry_key": pricing.registry_key,
            # The provider's own page this price was read on; absent when we have not seen it there
            **({"price_page_url": pricing.price_page_url, "price_page_read_on": pricing.price_page_read_on}
               if pricing.price_page_url else {}),
        }

    @staticmethod
    def _serialize_status(status) -> Dict[str, Any]:
        """Convert ProviderStatusInfo to JSON-serializable dict."""
        return {
            "provider_name": status.provider_name,
            "is_available": status.is_available,
            "error_message": status.error_message,
            "models_count": status.models_count,
        }
