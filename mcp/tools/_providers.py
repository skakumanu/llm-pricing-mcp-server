"""Shared by estimate_cost and compare_costs: one model, several providers (v1.93.0)."""
from typing import Any, Dict, List, Optional, Tuple

from src.services.cost_calculator import TokenCost
from src.services.currency import LocaleContext, localize_cost


def provider_options(
    ranked: List[Tuple[Any, TokenCost]], locale: LocaleContext
) -> Optional[List[Dict[str, Any]]]:
    """Every provider's cost for one model, cheapest first; None when only one sells it."""
    if len(ranked) < 2:
        return None
    options = []
    for offer, cost in ranked:
        row: Dict[str, Any] = {
            "provider": offer.provider,
            "input_cost": round(cost.input_cost, 6),
            "output_cost": round(cost.output_cost, 6),
            "total_cost": round(cost.total_cost, 6),
        }
        if locale.active:
            row["local_cost"] = localize_cost(
                cost.input_cost, cost.output_cost, cost.total_cost, locale
            ).model_dump()
        options.append(row)
    return options
