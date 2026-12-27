"""MCP Tool: Recommend a model from a free-text use-case description."""
from dataclasses import replace
from typing import Any, Dict, Optional

from mcp.tools._client import (
    client_response_fields,
    no_runnable_model_error,
    resolve_tool_client,
    with_runnable_count,
)
from mcp.tools._locale import resolve_tool_locale
from src.services.currency import LocaleContext, conversion_metadata, local_prices_for
from src.services.model_sizes import parse_max_size
from src.services.pick_words import Reading, read_words
from src.services.pricing_aggregator import PricingAggregatorService
from src.services.quality_tradeoff_caveat import build_quality_tradeoff_caveat
from src.services.recommendation_cache import RecommendationCache
from src.services.router import ModelRouter, RouterConstraints
from src.services.task_profiles import (
    detect_secondary_task_signal,
    get_task_description,
    infer_task_type,
    list_task_types,
)


# task_profiles.infer_task_type() uses a richer, human-facing vocabulary
# (classification, extraction, summarization, qa, code_generation, translation,
# chat, content_generation, reasoning, function_calling, data_analysis, rewrite)
# than ModelRouter._TASK_USE_CASES (code, chat, analysis, summarization,
# code_completion, code_chat, code_refactor, agentic_coding), which is the
# vocabulary the router's task-based hard filter actually understands. Only
# "chat" and "summarization" happen to spell identically across both. Map the
# task_profiles vocabulary onto the router's before building RouterConstraints
# so the task-type filter isn't silently skipped for the other ten task types.
# The task_profiles-vocabulary value is still what's returned to the caller
# (in `task_type`/`task_description`) since it's more descriptive; this map
# only affects what's passed to the routing engine.
_TASK_TYPE_TO_ROUTER_TASK_TYPE = {
    "classification": "analysis",
    "extraction": "summarization",
    "summarization": "summarization",
    "qa": "analysis",
    "code_generation": "code",
    "translation": "chat",
    "chat": "chat",
    "content_generation": "chat",
    "reasoning": "analysis",
    "function_calling": "agentic_coding",
    "data_analysis": "analysis",
    "rewrite": "chat",
}


def _to_router_task_type(task_type: str) -> str:
    """Translate a task_profiles task_type into the router's own vocabulary."""
    return _TASK_TYPE_TO_ROUTER_TASK_TYPE.get(task_type, task_type)


def _reading_for(description: str, task_type: Optional[str]) -> Reading:
    """What the work is: the words, unless the caller also named a task type that says otherwise (v1.120.0)."""
    reading = read_words(description)
    if task_type == "code_generation":
        return replace(reading, kind="coding", level=None, topic=None)
    if task_type is not None and reading.kind == "coding":
        return replace(reading, kind="general")
    return reading


def _model_summary(m, locale: Optional[LocaleContext] = None) -> Dict[str, Any]:
    """Build a compact JSON-friendly summary of a PricingMetrics model.

    With an active locale the summary also carries ``local_prices`` (v1.76.0);
    the USD keys are unchanged either way.
    """
    avg_cost_1m = (m.cost_per_input_token + m.cost_per_output_token) / 2 * 1_000_000
    summary = {
        "model_name": m.model_name,
        "provider": m.provider,
        "quality_score": m.quality_score,
        "avg_cost_per_1m_tokens_usd": round(avg_cost_1m, 4),
        "cost_per_input_token": m.cost_per_input_token,
        "cost_per_output_token": m.cost_per_output_token,
        "context_window": m.context_window,
        "supports_function_calling": m.supports_function_calling,
        "supports_vision": m.supports_vision,
        "is_reasoning_model": m.is_reasoning_model,
        "pricing_model": m.pricing_model,
        "subscription_monthly_usd": m.subscription_monthly_usd,
    }
    if m.quality_source is not None:
        summary["quality_source"] = m.quality_source.model_dump()
    if m.access is not None:
        summary["access"] = m.access.model_dump()
    if m.size is not None:
        summary["size"] = m.size.model_dump()
    if locale is not None and locale.active:
        summary["local_prices"] = local_prices_for(m, locale).model_dump()
    return summary


class RecommendModelTool:
    """Say which model, and for coding which effort level, to start with for plain words.

    ``answer`` and ``pick`` are the same as from GET /pick and the npm ``pick`` command
    (v1.120.0): all of them use ``src/services/pick.py``. The words decide the kind of work.
    Only a ``task_type`` the caller names filters models by their described use cases.
    Read-only: no feedback submission.
    """

    def __init__(self, aggregator: Optional[PricingAggregatorService] = None):
        self.service = aggregator or PricingAggregatorService()
        self.router = ModelRouter(self.service)
        # ~5 minute in-memory cache so repeated/equivalent requests (e.g. an
        # IDE re-asking on every keystroke pause) skip full recomputation.
        # Instance-scoped: a fresh RecommendModelTool() (as tests construct)
        # gets its own cache, never sharing hits with /router/recommend's.
        # name="recommend_model" opts this instance into the process-lifetime
        # hit/miss registry exposed by get_cache_stats (aggregated across
        # every RecommendModelTool instance in-process, since this cache is
        # not a true singleton).
        self._cache = RecommendationCache(name="recommend_model")

    async def execute(self, arguments: Dict[str, Any]) -> Dict[str, Any]:
        try:
            description = arguments.get("description")
            if not description or not isinstance(description, str) or not description.strip():
                return {
                    "success": False,
                    "error": "description is required and must be a non-empty string",
                }

            locale = resolve_tool_locale(arguments)
            if isinstance(locale, dict):
                return locale

            client_res = resolve_tool_client(arguments)

            task_type_arg: Optional[str] = arguments.get("task_type")
            valid_types = list_task_types()
            if task_type_arg and task_type_arg not in valid_types:
                return {
                    "success": False,
                    "error": f"Unknown task_type '{task_type_arg}'. Valid options: {valid_types}",
                }

            inferred = task_type_arg is None
            task_type = task_type_arg if task_type_arg else infer_task_type(description)

            max_cost_per_1m_tokens = arguments.get("max_cost_per_1m_tokens")
            if max_cost_per_1m_tokens is not None:
                max_cost_per_1m_tokens = float(max_cost_per_1m_tokens)

            min_quality_score = arguments.get("min_quality_score")
            if min_quality_score is not None:
                min_quality_score = float(min_quality_score)

            min_context_window = arguments.get("min_context_window")
            if min_context_window is not None:
                min_context_window = int(min_context_window)

            max_size_billion = parse_max_size(arguments.get("max_size_billion"))

            monthly_budget_usd = arguments.get("monthly_budget_usd")
            if monthly_budget_usd is not None:
                monthly_budget_usd = float(monthly_budget_usd)

            reading = _reading_for(description, task_type_arg)
            constraints = RouterConstraints(
                work=reading.without_words(),
                max_cost_per_1m_tokens=max_cost_per_1m_tokens,
                min_quality_score=min_quality_score,
                min_context_window=min_context_window,
                max_size_billion=max_size_billion,
                preferred_provider=arguments.get("preferred_provider"),
                task_type=_to_router_task_type(task_type_arg) if task_type_arg else None,
                prefer_low_latency=bool(arguments.get("prefer_low_latency", False)),
                exclude_reasoning_models=bool(arguments.get("exclude_reasoning_models", False)),
                include_restricted=bool(arguments.get("include_restricted", False)),
                # Canonical id when recognised; the raw value otherwise (the
                # router ignores it, the cache key still distinguishes it).
                client=(
                    client_res.entry.id if client_res.entry
                    else (arguments.get("client") or arguments.get("ide_context"))
                ),
                monthly_budget_usd=monthly_budget_usd,
                estimated_monthly_requests=int(arguments.get("estimated_monthly_requests", 1000)),
                avg_input_tokens=int(arguments.get("avg_input_tokens", 500)),
                avg_output_tokens=int(arguments.get("avg_output_tokens", 200)),
            )

            result = await self._cache.get_or_compute(
                constraints, lambda: self.router.get_optimal_model(constraints)
            )
            if result is None and client_res.entry is not None:
                err = no_runnable_model_error(client_res)
                err.update({"task_type": task_type, "task_type_inferred": inferred})
                return err
            if result is None:
                return {
                    "success": False,
                    "error": (
                        "No model matched the given constraints. Try relaxing cost, "
                        "quality, context window or size filters."
                    ),
                    "task_type": task_type,
                    "task_type_inferred": inferred,
                }

            caveats = []

            # Caveat 1: classification uncertainty. Only meaningful when we
            # did the classifying ourselves (task_type was inferred, not
            # caller-supplied) and it landed on the "chat" fallback, which is
            # infer_task_type's catch-all for anything that didn't match a
            # more specific rule. If the description also carries softer
            # signals of a higher-stakes category, tell the caller both the
            # inferred category and the plausible alternative.
            if inferred and task_type == "chat":
                secondary_signal = detect_secondary_task_signal(description)
                if secondary_signal is not None:
                    caveats.append(
                        {
                            "type": "classification_uncertainty",
                            "message": (
                                f"This description was auto-classified as '{task_type}', but it also "
                                f"contains language suggestive of '{secondary_signal}', a higher-stakes "
                                "task category. If that's a better fit, pass task_type explicitly to "
                                "re-run this recommendation against the right category."
                            ),
                            "inferred_task_type": task_type,
                            "plausible_alternative_task_type": secondary_signal,
                        }
                    )

            # Caveat 2: quality tradeoff. The router puts quality first, but
            # the caller's limits (price, budget, size, client) can leave
            # only weaker models. That's a fine tradeoff for tasks
            # where a mediocre answer is a minor inconvenience, but a poor
            # fit for tasks where a wrong answer is costly to discover and
            # fix downstream. Shared with session_recommendation.py so the
            # two entry points can't drift on this safety behavior.
            quality_tradeoff_caveat = build_quality_tradeoff_caveat(result.recommended.quality_score)
            if quality_tradeoff_caveat is not None:
                caveats.append(quality_tradeoff_caveat)

            response = {
                "success": True,
                "answer": result.answer,
                "pick": result.pick.pick_dict() if result.pick else None,
                "read_as": reading.kind,
                "description": description,
                "task_type": task_type,
                "task_type_inferred": inferred,
                "task_description": get_task_description(task_type),
                "recommended": _model_summary(result.recommended, locale),
                "score": result.score,
                "reason": result.reason,
                "alternatives": [_model_summary(m, locale) for m in result.alternatives],
                "cached": result.cached,
            }
            client_res = with_runnable_count(client_res, result.runnable_models)
            response.update(client_response_fields(client_res))
            if caveats:
                response["caveats"] = caveats
            if locale.active:
                response["currency_conversion"] = conversion_metadata(locale)
            return response

        except (TypeError, ValueError) as e:
            return {"success": False, "error": f"Invalid argument: {e}", "error_type": type(e).__name__}
        except Exception as e:
            return {"success": False, "error": str(e), "error_type": type(e).__name__}
