"""Arbitrage Routing Engine.

Selects the optimal LLM model for a caller's constraints (cost, quality,
context window, provider preference, task type) and returns the best match
plus up to 3 alternatives.

Recommendations put quality first (v1.117.0), by the rule in ``pick.py``: the
cheapest model within 10% of the top quality score. Since v1.120.0 a request that
says what the work is gets the same pick as the npm ``pick`` command, with an effort
level for coding. Ranking by quality per dollar let tiny models win on price alone. The dispatch gateway,
whose calls are billed to customers, still orders by quality per dollar.
"""
import logging
from dataclasses import dataclass, field, replace
from typing import List, Optional, Tuple

from src.services.benchmark_service import enrich_models
from src.services.client_models import (
    ClientEntry,
    is_runnable,
    resolve_client,
    restriction_label,
)
from src.services.model_access import is_restricted
from src.services.model_sizes import within_size
from src.services.pick import Answer, answer, order
from src.services.pick_words import Reading

logger = logging.getLogger(__name__)

# Task types that the published coding test is about. Completing a line is other work, so it is not here.
_CODING_TASKS = frozenset({"code", "code_refactor", "agentic_coding"})
_NO_READING = Reading("unclear")


@dataclass
class RouterConstraints:
    """Hard and soft constraints for model selection."""

    max_cost_per_1m_tokens: Optional[float] = None
    min_quality_score: Optional[float] = None
    min_context_window: Optional[int] = None
    # Only models recorded at this size or smaller; an unrecorded size never passes (v1.114.0)
    max_size_billion: Optional[float] = None
    preferred_provider: Optional[str] = None
    # Supported values: "code" | "chat" | "analysis" | "summarization" |
    #   "code_completion" | "code_chat" | "code_refactor" | "agentic_coding"
    task_type: Optional[str] = None
    # What the caller's own words say (v1.120.0): read_words(...).without_words()
    work: Optional[Reading] = None
    prefer_low_latency: bool = False
    exclude_reasoning_models: bool = False
    # Models only approved organizations can use are left out unless the caller asks,
    # either for all of them or (dispatch) by naming one. Names are lowercase.
    include_restricted: bool = False
    named_models: Tuple[str, ...] = ()
    # AI coding client / MCP client (see src/services/client_models.py). A
    # recognised client RESTRICTS the candidate set to models it can run before
    # ranking (v1.85.0); an unrecognised value changes nothing.
    client: Optional[str] = None
    # Deprecated alias of ``client`` (the six legacy values still resolve).
    ide_context: Optional[str] = None
    monthly_budget_usd: Optional[float] = None
    estimated_monthly_requests: int = 1000
    avg_input_tokens: int = 500
    avg_output_tokens: int = 200

    def __post_init__(self) -> None:
        # Models described as made for other work are no alternatives for coding
        if self.task_type is None and self.work is not None and self.work.kind == "coding":
            self.task_type = "code"


@dataclass
class RouterResult:
    """Result of a routing decision."""

    recommended: object  # PricingMetrics
    score: float
    reason: str
    alternatives: List[object] = field(default_factory=list)
    # Set to True by RecommendationCache.get_or_compute() when this result is
    # served from cache rather than freshly computed. get_optimal_model()
    # itself never sets this — it always returns cached=False.
    cached: bool = False
    # Set when a recognised client applied: id, and how many models it can run
    # (counted before the other hard filters).
    client_id: Optional[str] = None
    runnable_models: Optional[int] = None
    # The answer every way of asking gives (v1.120.0): short text and, unless nothing can be
    # picked for this work, the model to start with, which is also `recommended`.
    pick: Optional[Answer] = None

    @property
    def answer(self) -> str:
        """The answer in a few plain sentences."""
        if self.pick is not None and (self.pick.pick is not None or self.pick.kind in ("3d", "media")):
            return self.pick.answer
        m = self.recommended
        return (f"Start with {m.model_name} from {m.provider}. It is the cheapest match, and no match has a quality score, "
                "so nothing here says how good it is.")


class ModelRouter:
    """Selects the optimal model from live pricing + quality enrichment."""

    # task_type -> list of use_case substrings to match
    _TASK_USE_CASES = {
        "code": ["code", "coding", "programming", "developer"],
        "chat": ["chat", "conversation", "general", "assistant"],
        "analysis": ["analysis", "reasoning", "research", "data"],
        "summarization": ["summar", "extract", "document"],
        # IDE / coding-specific task types
        "code_completion": ["code", "coding", "completion", "inline", "programming"],
        "code_chat": ["chat", "code", "coding", "assistant", "conversation"],
        "code_refactor": ["refactor", "code", "coding", "improvement", "analysis"],
        "agentic_coding": ["agentic", "code", "coding", "tool", "agent", "multi-step"],
    }

    def __init__(self, aggregator) -> None:
        self._aggregator = aggregator

    async def get_optimal_model(
        self, constraints: RouterConstraints
    ) -> Optional[RouterResult]:
        """
        Fetch live pricing, enrich with quality scores, apply constraints,
        and return the best model + up to 3 alternatives.
        """
        models, _ = await self._aggregator.get_all_pricing_async()
        if not models:
            return None

        models = await enrich_models(models)

        entry = _client_entry(constraints)
        runnable_count = (
            sum(1 for m in models if is_runnable(entry, m)) if entry is not None else None
        )

        candidates = self.rank_models(models, constraints)
        if not candidates:
            return None

        best = candidates[0]
        alternatives = candidates[1:4]

        best_score = self._score_model(best, constraints)
        avg_cost_1m = _avg_cost_1m(best)

        picked = self.pick(models, constraints)

        best_projected = None
        if constraints.monthly_budget_usd is not None:
            pricing_model = getattr(best, "pricing_model", "per_token")
            sub_price = getattr(best, "subscription_monthly_usd", None)
            if pricing_model == "subscription" and sub_price is not None:
                best_projected = sub_price
            else:
                best_projected = (
                    constraints.estimated_monthly_requests
                    * (
                        constraints.avg_input_tokens * best.cost_per_input_token
                        + constraints.avg_output_tokens * best.cost_per_output_token
                    )
                )

        reason = _build_reason(
            best, best_score, avg_cost_1m, constraints, projected_monthly=best_projected, picked=picked)

        return RouterResult(
            recommended=best,
            score=round(best_score, 4),
            reason=reason,
            alternatives=alternatives,
            pick=picked,
            client_id=entry.id if entry is not None else None,
            runnable_models=runnable_count,
        )

    def pick(self, models: List[object], constraints: RouterConstraints) -> Optional[Answer]:
        """The answer for this request's work, from the models that meet its filters (v1.120.0)."""
        reading = _reading(constraints)
        options = {"weight": lambda m: self._preference_weight(m, constraints), "include_restricted": True}

        def fitting(c: RouterConstraints) -> List[object]:
            return [m for m in models if self.hard_filter_reason(m, c) is None]

        if reading.kind == "coding":
            # Results of a coding test say more about coding than the texts that the task filter reads.
            # The limits are prices per token and general scores, so here they only filter.
            tested = answer(fitting(replace(constraints, task_type=None, work=None)), reading,
                            narrowed=_narrowed(constraints, coding=True), **options)
            if tested is not None and tested.pick is not None:
                return tested
        return answer(fitting(constraints), reading, max_cost=constraints.max_cost_per_1m_tokens,
                      min_score=constraints.min_quality_score, narrowed=_narrowed(constraints, coding=False),
                      without_test=True, **options)

    def rank_models(self, models: List[object], constraints: RouterConstraints) -> List[object]:
        """Apply the hard filters and return every survivor, best first.

        recommended = ranked[0], alternatives = ranked[1:4]. The order is ``pick.order``
        (v1.117.0): with ``min_quality_score`` the cheapest first; with only
        ``max_cost_per_1m_tokens``, or for demanding work, the highest quality first;
        otherwise models within 10% of the top score, cheapest first, then the others
        by quality. For coding, models with a result in the published test come before
        that, ordered the same way by the cost and score of one attempt (v1.120.0).

        The caller's preferences weigh on both sides: they raise or lower a model's
        quality and, the other way round, its price. Models with no quality score
        come last, cheapest first.
        """
        candidates = [m for m in models if self.hard_filter_reason(m, constraints) is None]
        weight = {id(m): self._preference_weight(m, constraints) for m in candidates}

        def price(m) -> float:
            return _avg_cost_1m(m) / weight[id(m)]

        ranked = order(
            [m for m in candidates if m.quality_score is not None],
            cost=price, score=lambda m: m.quality_score * weight[id(m)],
            capped=constraints.max_cost_per_1m_tokens is not None,
            floored=constraints.min_quality_score is not None,
            demanding=_reading(constraints).level == "demanding",
        ) + sorted((m for m in candidates if m.quality_score is None), key=price)

        picked = self.pick(models, constraints)
        if picked is not None and picked.ranked:
            # Coding ranks models by effort level, so each model counts once, at its best place
            first = [o.entry for o in picked.ranked] if picked.kind == "coding" else [picked.pick.entry]
            ranked = list({id(m): m for m in first + ranked}.values())
        return ranked

    def rank_by_value(self, models: List[object], constraints: RouterConstraints) -> List[object]:
        """Apply the hard filters and return every survivor, most quality per dollar first.

        The dispatch gateway's ``balanced`` order. It is kept apart from rank_models()
        because dispatch makes real calls on the customer's own keys: a change here
        changes what they pay.
        """
        candidates = [m for m in models if self.hard_filter_reason(m, constraints) is None]
        candidates.sort(key=lambda m: self._score_model(m, constraints), reverse=True)
        return candidates

    def hard_filter_reason(self, m, constraints: RouterConstraints) -> Optional[str]:
        """Name the first hard constraint `m` fails, or None when it passes them all.

        Checked in the order the filters have always run. The dispatch gateway
        reports the returned code in its receipt's exclusion list; rank_models()
        keeps exactly the models for which this returns None.
        """
        entry = _client_entry(constraints)
        if entry is not None and not is_runnable(entry, m):
            return "not_runnable_in_client"

        if (
            not constraints.include_restricted
            and is_restricted(m)
            and m.model_name.lower() not in constraints.named_models
        ):
            return "restricted_access"

        avg_cost_1m = _avg_cost_1m(m)

        if constraints.max_cost_per_1m_tokens is not None:
            if avg_cost_1m > constraints.max_cost_per_1m_tokens:
                return "above_cost_ceiling"

        if constraints.min_quality_score is not None:
            if m.quality_score is None or m.quality_score < constraints.min_quality_score:
                return "below_quality_floor"

        if constraints.min_context_window is not None:
            if m.context_window is None or m.context_window < constraints.min_context_window:
                return "context_window_too_small"

        if constraints.max_size_billion is not None and not within_size(m, constraints.max_size_billion):
            return "above_size_limit"

        if constraints.task_type is not None:
            task_keywords = self._TASK_USE_CASES.get(constraints.task_type.lower(), [])
            if task_keywords and m.use_cases:
                use_case_text = " ".join(m.use_cases).lower()
                if not any(kw in use_case_text for kw in task_keywords):
                    return "task_type_mismatch"

        if constraints.exclude_reasoning_models and m.is_reasoning_model:
            return "reasoning_model_excluded"

        if constraints.monthly_budget_usd is not None:
            pricing_model = getattr(m, "pricing_model", "per_token")
            sub_price = getattr(m, "subscription_monthly_usd", None)
            if pricing_model == "subscription" and sub_price is not None:
                # subscription tool: monthly cost IS the subscription price
                if sub_price > constraints.monthly_budget_usd:
                    return "over_monthly_budget"
            else:
                # per-token tool: project monthly cost from request estimates
                projected = (
                    constraints.estimated_monthly_requests
                    * (
                        constraints.avg_input_tokens * m.cost_per_input_token
                        + constraints.avg_output_tokens * m.cost_per_output_token
                    )
                )
                if projected > constraints.monthly_budget_usd:
                    return "over_monthly_budget"

        return None

    def _score_model(self, m, constraints: RouterConstraints) -> float:
        """quality_value_score with the caller's preferences applied."""
        return (m.quality_value_score or 0.0) * self._preference_weight(m, constraints)

    def _preference_weight(self, m, constraints: RouterConstraints) -> float:
        """How much the caller's preferences favour `m`: above 1 for, below 1 against."""
        _latency_sensitive = constraints.task_type in ("code_completion",) or constraints.prefer_low_latency
        weight = 1.0

        # Preferred provider gets a 10% boost
        if (
            constraints.preferred_provider
            and m.provider.lower() == constraints.preferred_provider.lower()
        ):
            weight *= 1.10

        # client: inside the restricted set, the client's own plans get a strong
        # boost; same-provider, non-native models get a mild one
        entry = _client_entry(constraints)
        if entry is not None:
            if any(np in m.provider.lower() for np in entry.native_providers):
                if getattr(m, "ide_native", False):
                    weight *= 5.0   # strong: user is in this IDE, prefer its own tooling
                else:
                    weight *= 1.15  # mild: matching provider but not an IDE-native tool

        # Latency-sensitive tasks: penalise slow models, reward fast ones. Only a
        # measured latency counts (v1.94.0); an estimate must never change a pick.
        latency = m.measured_latency_ms
        if _latency_sensitive and latency is not None:
            if latency <= 300:
                weight *= 1.20
            elif latency >= 2000:
                weight *= 0.70

        # Penalise high-token-cost reasoning models for token-efficiency tasks
        if constraints.task_type in ("code_completion", "code_chat"):
            if m.is_reasoning_model:
                weight *= 0.60

        return weight


def _client_entry(constraints: RouterConstraints) -> Optional[ClientEntry]:
    """The recognised client in effect (``client`` wins over legacy ``ide_context``)."""
    return resolve_client(constraints.client or constraints.ide_context)


def _reading(c: RouterConstraints) -> Reading:
    """What the work is: the caller's words when there are any, else the task type."""
    if c.work is not None:
        return c.work
    return Reading("coding") if (c.task_type or "").lower() in _CODING_TASKS else _NO_READING


def _narrowed(c: RouterConstraints, coding: bool) -> bool:
    """Whether a filter or preference, other than the limits a pick names itself, shaped the choice."""
    limits = (c.max_cost_per_1m_tokens, c.min_quality_score) if coding else (c.task_type,)
    return _client_entry(c) is not None or c.prefer_low_latency or c.exclude_reasoning_models or any(
        value is not None for value in (*limits, c.min_context_window, c.max_size_billion, c.preferred_provider,
                                        c.monthly_budget_usd))


def _avg_cost_1m(m) -> float:
    """USD per 1M tokens, counting input and output tokens equally."""
    return (m.cost_per_input_token + m.cost_per_output_token) / 2 * 1_000_000


def pick_rule(model, c: RouterConstraints, picked: Optional[Answer] = None) -> str:
    """Why rank_models() put `model` first, in plain words."""
    if picked is not None and picked.pick is not None and picked.kind == "coding":
        return f"at {picked.pick.effort} effort, {picked.reason} in a published coding test"
    if _reading(c).level == "demanding" and model.quality_score is not None and c.min_quality_score is None \
            and c.max_cost_per_1m_tokens is None:
        return "highest quality score, because the work is demanding"
    if model.quality_score is None:
        return "cheapest match; no match has a quality score"
    if c.min_quality_score is not None:
        limits = f"scoring {c.min_quality_score:g} or more"
        if c.max_cost_per_1m_tokens is not None:
            limits += f" at ${c.max_cost_per_1m_tokens:g} or less per 1M tokens"
        return f"cheapest match {limits}"
    if c.max_cost_per_1m_tokens is not None:
        return f"highest quality score at ${c.max_cost_per_1m_tokens:g} or less per 1M tokens"
    return "cheapest match within 10% of the top quality score"


def _build_reason(
    model,
    score: float,
    cost_1m: float,
    c: RouterConstraints,
    projected_monthly: Optional[float] = None,
    picked: Optional[Answer] = None,
) -> str:
    parts = [
        f"{model.model_name} ({model.provider})",
        pick_rule(model, c, picked),
        f"quality_value_score={score:.2f}",
    ]
    if model.quality_score is not None:
        parts.append(f"quality={model.quality_score:.0f}/100")
    if getattr(model, "pricing_model", "per_token") == "subscription":
        sub = getattr(model, "subscription_monthly_usd", None)
        parts.append(f"subscription=${sub}/mo" if sub else "subscription pricing")
    else:
        parts.append(f"cost=${cost_1m:.2f}/1M tokens")
    if c.preferred_provider and model.provider.lower() == c.preferred_provider.lower():
        parts.append("preferred provider bonus applied")
    entry = _client_entry(c)
    if entry is not None:
        parts.append(f"client={entry.id} (restricted to {restriction_label(entry)})")
    if c.max_size_billion is not None:
        parts.append(f"size={model.size.billion_parameters:g} billion parameters")
    if c.exclude_reasoning_models:
        parts.append("reasoning models excluded")
    if is_restricted(model):
        parts.append("restricted: " + model.access.note)
    if c.prefer_low_latency:
        latency = model.measured_latency_ms
        parts.append(
            f"latency={latency:.0f}ms (measured)" if latency is not None
            else "latency not measured, so it did not affect this pick"
        )
    if projected_monthly is not None:
        parts.append(f"projected_monthly=${projected_monthly:.2f}")
    return "; ".join(parts)


# ---- Singleton wiring -------------------------------------------------------

_router: Optional[ModelRouter] = None


def init_router(aggregator) -> ModelRouter:
    """Create and register the singleton ModelRouter."""
    global _router
    _router = ModelRouter(aggregator)
    return _router


def get_router() -> ModelRouter:
    """Return the singleton router (must call init_router() first)."""
    if _router is None:
        raise RuntimeError("ModelRouter has not been initialized")
    return _router
