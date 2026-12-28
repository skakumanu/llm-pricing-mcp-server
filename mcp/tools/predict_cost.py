"""MCP Tool: Predict real cost from a prompt before making any API call."""
from dataclasses import replace
from typing import Any, Dict, Optional

from src.services.benchmark_service import enrich_models
from src.services.cost_calculator import RequestSize, model_assumptions, request_cost, tokens_x
from src.services.model_access import is_restricted
from src.services.pricing_aggregator import PricingAggregatorService
from src.services.task_costs import EFFORT_LEVELS, compare_at_effort
from src.services.task_profiles import (
    estimate_output_tokens,
    get_task_description,
    infer_task_type,
    list_task_types,
)
from src.services.token_counter import (
    compute_cache_savings,
    count_tokens,
)


class PredictCostTool:
    """Tool that counts tokens in an actual prompt and returns ranked model costs."""

    def __init__(self, aggregator: Optional[PricingAggregatorService] = None):
        self.service = aggregator or PricingAggregatorService()

    async def execute(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        try:
            prompt = arguments.get("prompt", "")
            if not prompt:
                return {"success": False, "error": "prompt is required"}

            task_type_arg: Optional[str] = arguments.get("task_type")
            top_n: int = min(int(arguments.get("top_n", 10)), 50)
            cache_hit_ratio: float = float(arguments.get("cache_hit_ratio", 0.0))
            cache_hit_ratio = max(0.0, min(1.0, cache_hit_ratio))
            require_fn_calling: bool = bool(arguments.get("require_function_calling", False))
            require_vision: bool = bool(arguments.get("require_vision", False))
            include_restricted: bool = bool(arguments.get("include_restricted", False))
            min_context: Optional[int] = arguments.get("min_context_tokens")
            thinking_tokens = int(arguments.get("thinking_tokens") or 0)
            if thinking_tokens < 0:
                return {"success": False, "error": "thinking_tokens must be non-negative"}
            batch: bool = bool(arguments.get("batch", False))

            effort: Optional[str] = arguments.get("effort")
            if effort is not None and effort not in EFFORT_LEVELS:
                return {
                    "success": False,
                    "error": f"Unknown effort '{effort}'. Valid options: {list(EFFORT_LEVELS)}",
                }

            # Validate task_type if provided
            valid_types = list_task_types()
            if task_type_arg and task_type_arg not in valid_types:
                return {
                    "success": False,
                    "error": f"Unknown task_type '{task_type_arg}'. Valid options: {valid_types}",
                }

            # Count input tokens from the actual prompt
            input_tokens = count_tokens(prompt)

            # Resolve task type
            inferred = task_type_arg is None
            task_type = task_type_arg if task_type_arg else infer_task_type(prompt)
            output_tokens = estimate_output_tokens(task_type, input_tokens)

            # Fetch all models
            all_pricing, _ = await self.service.get_all_pricing_async()

            # Filter by capability constraints
            candidates = [
                m for m in all_pricing
                if m.pricing_model == "per_token"
                and m.price_confirmed  # never rank a model whose price we don't know
                and (include_restricted or not is_restricted(m))
                and (not require_fn_calling or m.supports_function_calling)
                and (not require_vision or m.supports_vision)
                and (min_context is None or (m.context_window or 0) >= min_context)
            ]

            if not candidates:
                return {
                    "success": False,
                    "error": "No models match the specified capability constraints",
                }

            # Enrich with quality-benchmark data so best_value_pick has real
            # quality_value_score data to rank on, same as router.py / optimize_workload.py.
            candidates = await enrich_models(candidates)

            # Compute cost for each candidate. The counter knows one way to split text, so models that
            # are known to make more tokens of the same text get that many more (v1.124.0).
            ranked = []
            published = {}  # (provider, model) -> its published task costs
            for m in candidates:
                if m.task_costs:
                    published[(m.provider, m.model_name)] = [t.model_dump() for t in m.task_costs]
                more = tokens_x(m.model_name)
                size = RequestSize(round(input_tokens * more), round(output_tokens * more), thinking_tokens, batch=batch)
                token_cost = request_cost(m, size)
                input_cost = token_cost.input_cost
                output_cost = token_cost.output_cost
                total_cost = token_cost.total_cost
                reused = replace(size, cached_input_tokens=round(size.input_tokens * cache_hit_ratio))
                effective_cost = request_cost(m, reused).total_cost
                cache_savings = max(0.0, total_cost - effective_cost)

                ranked.append({
                    "model_name": m.model_name,
                    "provider": m.provider,
                    "estimated_input_cost_usd": round(input_cost, 8),
                    "estimated_output_cost_usd": round(output_cost, 8),
                    "estimated_total_cost_usd": round(total_cost, 8),
                    "cache_savings_usd": round(cache_savings, 8),
                    "effective_cost_usd": round(effective_cost, 8),
                    "tokens_x": more,
                    "assumes": model_assumptions(m, reused),
                    # null: no published cached price, so cache_savings_usd is 0
                    "cost_per_cached_input_token": m.cost_per_cached_input_token,
                    "cost_per_input_token": m.cost_per_input_token,
                    "quality_score": m.quality_score,
                    "quality_value_score": m.quality_value_score,
                    "context_window": m.context_window,
                    "supports_function_calling": m.supports_function_calling,
                    "supports_vision": m.supports_vision,
                    "batch_available": m.batch_available,
                })

            # Sort by effective cost ascending
            ranked.sort(key=lambda x: x["effective_cost_usd"])

            # Assign ranks
            for i, entry in enumerate(ranked):
                entry["rank"] = i + 1

            top = ranked[:top_n]
            # Shown beside the estimate, never mixed into it or into the ranking
            for entry in top:
                entry["task_costs"] = published.get((entry["provider"], entry["model_name"]))
            cheapest = top[0] if top else None

            # Best value: highest quality_value_score among top-5 with a known score
            top5_with_quality = [
                e for e in ranked[:5] if e["quality_value_score"] is not None
            ]
            best_value = (
                max(top5_with_quality, key=lambda x: x["quality_value_score"])
                if top5_with_quality
                else None
            )

            # Cache tip
            cache_tip = None
            if cache_hit_ratio == 0.0:
                cacheable = [
                    e for e in top
                    if e["cost_per_cached_input_token"] is not None
                    and e["cost_per_cached_input_token"] < e["cost_per_input_token"]
                ]
                if cacheable:
                    sample = cacheable[0]
                    hypothetical_savings = compute_cache_savings(
                        input_tokens, sample["cost_per_input_token"], sample["cost_per_cached_input_token"], 0.8
                    )
                    cache_tip = (
                        f"Enable prompt caching: at 80% hit rate this call would save "
                        f"~${hypothetical_savings:.6f} on {sample['model_name']} ({sample['provider']})."
                    )

            return {
                "success": True,
                "input_tokens": input_tokens,
                "estimated_output_tokens": output_tokens,
                "task_type": task_type,
                "task_type_inferred": inferred,
                "task_description": get_task_description(task_type),
                "cache_hit_ratio": cache_hit_ratio,
                "total_candidates": len(candidates),
                "ranked_models": top,
                "cheapest_pick": cheapest,
                "best_value_pick": best_value,
                "cache_tip": cache_tip,
                "effort": effort,
                "estimate_note": (
                    (f"Estimates count {thinking_tokens:,} tokens of thinking for every model, billed as output. "
                     if thinking_tokens else
                     "Estimates count the answer only, with the same length for every model. Thinking is billed as "
                     "output too and is not included, so a high effort level can cost many times more. Pass "
                     "thinking_tokens to count it. ")
                    + "Each maker names its own effort levels, so the same name is not the same amount of thinking. "
                    "Claude 4.7 and later get 30% more tokens for the same text, because Anthropic says so of its "
                    "newer models. For other models the count can be some percent off."
                    + (" Batch prices are used where we have read them." if batch else "")
                ),
                # Every candidate with a result at this level, not only the top_n
                "published_task_costs": compare_at_effort(candidates, effort) if effort else None,
            }

        except Exception as e:
            return {
                "success": False,
                "error": str(e),
                "error_type": type(e).__name__,
            }
