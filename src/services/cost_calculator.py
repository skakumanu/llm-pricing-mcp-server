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
import re
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import Any, Dict, Iterable, List, Optional, Tuple

# v1.82.0: cap on models per comparison (POST /cost-estimate/batch and the
# compare_costs MCP tool). Both are public; without a cap one request could ask
# for an unbounded list and do a catalogue lookup per entry.
MAX_COMPARE_MODELS = 50

CACHED_TOO_LARGE = "cached_input_tokens is part of input_tokens, so it can't be larger"
_UNREAD_LONG_PROMPT = 100_000  # the shortest prompt at which a maker we have read charges more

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
    """Unrounded cost breakdown for one model's token usage. ``thinking_cost`` is part of ``output_cost``."""

    input_cost: float
    output_cost: float
    total_cost: float
    thinking_cost: float = 0.0


@dataclass(frozen=True)
class RequestSize:
    """Everything about one request that its bill depends on (v1.124.0)."""

    input_tokens: int
    output_tokens: int              # the answer
    thinking_tokens: int = 0        # billed as output
    cached_input_tokens: float = 0  # the part of input_tokens that was sent before; an average need not be whole
    batch: bool = False             # answers may come later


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


def is_long_prompt(pricing: Any, size: RequestSize) -> bool:
    """Whether the maker's long prompt prices hold. More than the model can read at once must be several requests."""
    rules, window = getattr(pricing, "price_rules", None), getattr(pricing, "context_window", None)
    return bool(rules and rules.long_prompt_from and size.input_tokens >= rules.long_prompt_from
                and (not window or size.input_tokens <= window))


def request_cost(pricing: Any, size: RequestSize, long_prices: bool = True) -> TokenCost:
    """
    What one request costs, with thinking, reused input, long prompts and batch jobs counted (v1.124.0).

    Nothing is guessed. A model whose rules we have not read gets its normal prices, and reused input with
    no published price of its own gets the full input price; ``model_assumptions`` says so. The calculator
    page does the same sum in ``bill()``, and tests/test_price_rules.py compares the two.
    """
    rules = getattr(pricing, "price_rules", None)
    fresh, reused = pricing.cost_per_input_token, getattr(pricing, "cost_per_cached_input_token", None)
    reused = fresh if reused is None else min(fresh, reused)
    out = pricing.cost_per_output_token
    if long_prices and is_long_prompt(pricing, size):
        fresh, reused, out = fresh * rules.long_input_x, reused * rules.long_input_x, out * rules.long_output_x
    if size.batch and rules and rules.batch_x:
        fresh, out = fresh * rules.batch_x, out * rules.batch_x
        reused = min(fresh, reused * (rules.batch_cached_x or rules.batch_x))
    input_cost = fresh * (size.input_tokens - size.cached_input_tokens) + reused * size.cached_input_tokens
    thinking_cost = out * size.thinking_tokens
    output_cost = out * size.output_tokens + thinking_cost
    return TokenCost(input_cost=input_cost, output_cost=output_cost, total_cost=input_cost + output_cost,
                     thinking_cost=thinking_cost)


def model_assumptions(pricing: Any, size: RequestSize) -> List[str]:
    """What the figure for this model rests on, one plain sentence each. Empty when nothing is special."""
    rules, window = getattr(pricing, "price_rules", None), getattr(pricing, "context_window", None)
    lines = []
    if window and size.input_tokens > window:
        lines.append(
            f"Our list says {pricing.model_name} reads at most {window:,} tokens at once, so this counts as several "
            "shorter requests."
        )
    elif is_long_prompt(pricing, size):
        start = rules.long_prompt_from
        limit = f"over {start - 1:,}" if start % 1000 == 1 else f"of {start:,} or more"
        lines.append(
            f"This is one long prompt. {pricing.provider} charges {rules.long_input_x:g} times the input price and "
            f"{rules.long_output_x:g} times the output price for prompts {limit} tokens. Split into shorter requests, "
            f"the same tokens cost {usd(request_cost(pricing, size, long_prices=False).total_cost)}."
        )
    elif rules is None and size.input_tokens > _UNREAD_LONG_PROMPT:
        lines.append(f"We haven't read whether {pricing.provider} charges more for prompts this long.")
    if size.batch and not (rules and rules.batch_x):
        lines.append(f"We haven't read a batch price for {pricing.model_name}, so this is the normal price.")
    if size.cached_input_tokens and getattr(pricing, "cost_per_cached_input_token", None) is None:
        lines.append(f"{pricing.model_name} has no known price for reused input, so all input is at the full price.")
    return lines


# Anthropic's pricing page, read 2026-12-28: "Claude 4.7 and later models [...] use a newer tokenizer [...] This
# tokenizer produces approximately 30% more tokens for the same text."
CLAUDE_TOKENS_X = 1.3
_CLAUDE = re.compile(r"claude-(?:opus|sonnet|haiku|fable|mythos)-(\d)(?:[.-](\d)(?!\d))?", re.I)


def tokens_x(model_name: str) -> float:
    """How many times more tokens this model makes of the same text than earlier models do (v1.124.0)."""
    found = _CLAUDE.search(model_name)
    return CLAUDE_TOKENS_X if found and (int(found[1]), int(found[2] or 0)) >= (4, 7) else 1.0


def shared_assumptions(models: List[Any], size: RequestSize) -> List[str]:
    """What the figures for these models count and leave out, one plain sentence each."""
    if size.thinking_tokens:
        lines = [f"Counts {size.thinking_tokens:,} tokens of thinking, billed as output."]
    else:
        lines = ["Leaves out thinking, which is billed as output, unless your output tokens include it"]
        more = request_cost(models[0], replace(size, thinking_tokens=1000)).thinking_cost if len(models) == 1 else 0
        lines[0] += f": 1,000 tokens of thinking add {usd(more)}." if more else "."
    if size.cached_input_tokens:
        lines.append(
            f"Counts {size.cached_input_tokens:,} input tokens as sent before. Storing them the first time can cost "
            "more and is left out."
        )
    if size.batch and any(getattr(m, "price_rules", None) and m.price_rules.batch_x for m in models):
        lines.append("Uses batch prices, so the answers come later, not at once.")
    if len({tokens_x(m.model_name) for m in models}) > 1:
        lines.append(
            "Uses the same token counts for every model. The same text is about 30% more tokens on Claude 4.7 and "
            "later than on earlier Claude models, says Anthropic."
        )
    return lines


def size_of(arguments: Dict[str, Any]) -> RequestSize:
    """The size in a tool call that passed ``check_extras``."""
    return RequestSize(
        arguments["input_tokens"], arguments["output_tokens"], arguments.get("thinking_tokens") or 0,
        arguments.get("cached_input_tokens") or 0, bool(arguments.get("batch")),
    )


def check_extras(arguments: Dict[str, Any]) -> Optional[str]:
    """What is wrong with the optional sizes in a tool call, or None. Leaving them out is fine."""
    thinking, cached = arguments.get("thinking_tokens") or 0, arguments.get("cached_input_tokens") or 0
    if thinking < 0 or cached < 0:
        return "thinking_tokens and cached_input_tokens must be non-negative"
    return CACHED_TOO_LARGE if cached > (arguments.get("input_tokens") or 0) else None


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


def rank_offers(offers: Iterable[Any], size: RequestSize) -> List[Tuple[Any, TokenCost]]:
    """
    Price the same model at every provider that sells it, cheapest first (v1.93.0).

    A name such as "mixtral-8x7b" can be listed by several providers at different
    rates. The ranking uses the caller's own token counts, because which provider is
    cheapest can depend on the input/output mix. Equal totals keep catalogue order,
    which puts a model's maker ahead of resellers.

    Args:
        offers: Pricing entries with cost_per_input_token and cost_per_output_token.
        size: The request, see ``RequestSize``.

    Returns:
        (offer, TokenCost) pairs, cheapest first.
    """
    priced = [(o, request_cost(o, size)) for o in offers]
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
    costs: Iterable[Tuple[str, str, float]], requests: float, per: str, request: RequestSize
) -> Dict[str, Any]:
    """
    What a steady number of requests costs a day, a month and a year (v1.122.0).

    Args:
        costs: (model name, provider, unrounded cost of ONE request in USD).
        requests: How many requests are sent in each period.
        per: The period, one of PERIODS.
        request: The size of one request, for the sentence.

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
    thinking = f", {request.thinking_tokens:,} of thinking" if request.thinking_tokens else ""
    size = f"{request.input_tokens:,} tokens in{thinking} and {request.output_tokens:,} out" + ("" if requests == 1 else " each")
    head = f"For {one} {'an' if per == 'hour' else 'a'} {per}, {size}:"
    return {
        "over_time": {"requests": requests, "per": per, "days_in_a_month": 30, "costs": rows},
        "answer": "\n".join([head, *lines]),
    }
