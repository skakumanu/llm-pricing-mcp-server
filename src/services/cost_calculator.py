"""Shared token-cost arithmetic for the REST / MCP-tool pairs that duplicate it.

Single implementation for the cost math behind:
  - POST /cost-estimate         <-> mcp/tools/estimate_cost.py
  - POST /cost-estimate/batch   <-> mcp/tools/compare_costs.py
  - POST /usage                 <-> mcp/tools/record_usage.py

Deliberately takes raw per-token rates and token counts rather than a
PricingMetrics object, keeping it decoupled from the pricing models and
trivially unit-testable. Returns unrounded floats — callers keep doing their
own rounding/formatting exactly as before, so no call site's output shape
changes.
"""
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Tuple

# v1.82.0: cap on models per comparison (POST /cost-estimate/batch and the
# compare_costs MCP tool). Both are public; without a cap one request could ask
# for an unbounded list and do a catalogue lookup per entry.
MAX_COMPARE_MODELS = 50

# v1.122.0: how many of each period make a day, a month and a year. A month is 30 days, a year is 365 days or 12 months.
_PERIODS = {
    "hour": (24, 30 * 24, 365 * 24),
    "day": (1, 30, 365),
    "week": (1 / 7, 30 / 7, 365 / 7),
    "month": (1 / 30, 1, 12),
    "year": (1 / 365, 1 / 12, 1),
}
PERIODS = tuple(_PERIODS)


@dataclass(frozen=True)
class TokenCost:
    """Unrounded cost breakdown for one model's token usage."""

    input_cost: float
    output_cost: float
    total_cost: float


def compute_token_cost(
    cost_per_input_token: float,
    cost_per_output_token: float,
    input_tokens: int,
    output_tokens: int,
) -> TokenCost:
    """
    Compute input/output/total cost for a given token usage at given per-token rates.

    Args:
        cost_per_input_token: Dollars per single input token.
        cost_per_output_token: Dollars per single output token.
        input_tokens: Number of input tokens.
        output_tokens: Number of output tokens.

    Returns:
        TokenCost with unrounded input_cost, output_cost, and total_cost.
    """
    input_cost = cost_per_input_token * input_tokens
    output_cost = cost_per_output_token * output_tokens
    total_cost = input_cost + output_cost
    return TokenCost(input_cost=input_cost, output_cost=output_cost, total_cost=total_cost)


def compute_usage_cost(pricing: Any, input_tokens: int, output_tokens: int, cached_input_tokens: int = 0) -> float:
    """
    What a completed call cost (v1.99.0): ``cached_input_tokens`` of the input at the model's reused-input price.

    A model with no published price for reused input is charged its full input price, never a guessed discount.
    """
    total = compute_token_cost(
        pricing.cost_per_input_token, pricing.cost_per_output_token, input_tokens, output_tokens
    ).total_cost
    if cached_input_tokens and pricing.cost_per_cached_input_token is not None:
        total -= cached_input_tokens * max(0.0, pricing.cost_per_input_token - pricing.cost_per_cached_input_token)
    return total


def rank_offers(offers: Iterable[Any], input_tokens: int, output_tokens: int) -> List[Tuple[Any, TokenCost]]:
    """
    Price the same model at every provider that sells it, cheapest first (v1.93.0).

    A name such as "mixtral-8x7b" can be listed by several providers at different
    rates. The ranking uses the caller's own token counts, because which provider is
    cheapest can depend on the input/output mix. Equal totals keep catalogue order,
    which puts a model's maker ahead of resellers.

    Args:
        offers: Pricing entries with cost_per_input_token and cost_per_output_token.
        input_tokens: Number of input tokens.
        output_tokens: Number of output tokens.

    Returns:
        (offer, TokenCost) pairs, cheapest first.
    """
    priced = [
        (o, compute_token_cost(o.cost_per_input_token, o.cost_per_output_token, input_tokens, output_tokens))
        for o in offers
    ]
    return sorted(priced, key=lambda pair: pair[1].total_cost)


def usd(amount: float) -> str:
    """Dollars for a reader: "$1,234.50", "$0.15" and, for less than ten cents, two figures such as "$0.0045"."""
    if amount >= 0.095 or amount == 0:
        return f"${amount:,.2f}"
    return f"${Decimal(f'{amount:.2g}').normalize():f}"


def check_volume(arguments: Dict[str, Any]) -> Optional[str]:
    """What is wrong with the ``requests`` and ``per`` of a tool call, or None. Leaving out both is fine."""
    requests, per = arguments.get("requests"), arguments.get("per")
    if requests is None and per is None:
        return None
    if isinstance(requests, bool) or not isinstance(requests, (int, float)) or not 0 < requests < float("inf"):
        return "requests must be a number above 0"
    return None if per in _PERIODS else f"per is required with requests: one of {', '.join(PERIODS)}"


def cost_over_time(
    costs: Iterable[Tuple[str, str, float]], requests: float, per: str, input_tokens: int, output_tokens: int
) -> Dict[str, Any]:
    """
    What a steady number of requests costs a day, a month and a year (v1.122.0).

    Args:
        costs: (model name, provider, unrounded cost of ONE request in USD).
        requests: How many requests are sent in each period.
        per: The period, one of PERIODS.
        input_tokens, output_tokens: The size of one request, for the sentence.

    Returns:
        ``over_time`` with the figures, and ``answer`` with the same in plain words.
    """
    day, month, year = _PERIODS[per]
    rows = [
        {"model_name": model, "provider": provider, "per_day": round(cost * requests * day, 6),
         "per_month": round(cost * requests * month, 6), "per_year": round(cost * requests * year, 6)}
        for model, provider, cost in costs
    ]
    lines = [
        f"{r['model_name']} from {r['provider']}: {usd(r['per_day'])} a day, {usd(r['per_month'])} a month, "
        f"{usd(r['per_year'])} a year"
        for r in rows
    ]
    one = "one request" if requests == 1 else f"{requests:,g} requests" if requests % 1 else f"{int(requests):,} requests"
    size = f"{input_tokens:,} tokens in and {output_tokens:,} out" + ("" if requests == 1 else " each")
    head = f"For {one} {'an' if per == 'hour' else 'a'} {per}, {size}:"
    return {
        "over_time": {"requests": requests, "per": per, "days_in_a_month": 30, "costs": rows},
        "answer": "\n".join([head, *lines]),
    }
