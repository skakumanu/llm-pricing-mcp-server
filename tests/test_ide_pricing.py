"""Tests for IDEPricingService and the new RouterConstraints fields."""
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.services.ide_pricing import IDEPricingService, _IDE_TOOLS  # noqa: E402
from src.services.router import ModelRouter, RouterConstraints  # noqa: E402
from src.models.pricing import PricingMetrics  # noqa: E402


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

UTC_DT = None  # let PricingMetrics use its default factory


def _pm(
    name,
    provider,
    inp,
    out,
    quality=None,
    context=None,
    use_cases=None,
    latency_ms=None,
    is_reasoning=False,
    ide_native=False,
    speed="estimate",
):
    m = PricingMetrics(
        model_name=name,
        provider=provider,
        cost_per_input_token=inp,
        cost_per_output_token=out,
        context_window=context,
        use_cases=use_cases or [],
        latency_ms=latency_ms,
        speed_source_kind=speed,
        is_reasoning_model=is_reasoning,
        ide_native=ide_native,
    )
    m.quality_score = quality
    return m


SAMPLE_MODELS = [
    _pm("gpt-4o",        "openai",    0.000005,   0.000015,  quality=87,  context=128000, use_cases=["Advanced coding", "chat"], latency_ms=500),
    _pm("gpt-4o-mini",   "openai",    0.00000015, 0.0000006, quality=72,  context=128000, use_cases=["chat", "Fast chat"],       latency_ms=250),
    _pm("claude-opus",   "anthropic", 0.000015,   0.000075,  quality=90,  context=200000, use_cases=["Advanced coding"],         latency_ms=800),
    _pm("o1-preview",    "openai",    0.000015,   0.000060,  quality=92,  context=128000, use_cases=["reasoning", "code"],       latency_ms=3000, is_reasoning=True),
    _pm("copilot-pro",   "github copilot", 0.0005, 0.0010,  quality=70,  context=8000,   use_cases=["code", "inline", "completion"], latency_ms=200, ide_native=True),
    _pm("cursor-pro",    "cursor",    0.0002,     0.0004,    quality=75,  context=128000, use_cases=["code", "agentic"],         latency_ms=350, ide_native=True),
]


def _make_aggregator(models=None):
    agg = MagicMock()
    agg.get_all_pricing_async = AsyncMock(
        return_value=(SAMPLE_MODELS if models is None else models, [])
    )
    return agg


# ---------------------------------------------------------------------------
# IDEPricingService tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_ide_service_returns_models():
    svc = IDEPricingService()
    models = await svc.fetch_pricing_data()
    assert len(models) > 0


@pytest.mark.asyncio
async def test_ide_service_count_matches_tool_list():
    svc = IDEPricingService()
    models = await svc.fetch_pricing_data()
    assert len(models) == len(_IDE_TOOLS)


@pytest.mark.asyncio
async def test_ide_service_all_are_pricing_metrics():
    svc = IDEPricingService()
    models = await svc.fetch_pricing_data()
    for m in models:
        assert isinstance(m, PricingMetrics)


@pytest.mark.asyncio
async def test_ide_service_subscription_monthly_set():
    svc = IDEPricingService()
    models = await svc.fetch_pricing_data()
    for m in models:
        assert m.subscription_monthly_usd is not None, f"{m.model_name} missing subscription_monthly_usd"


@pytest.mark.asyncio
async def test_ide_service_pricing_model_is_subscription():
    svc = IDEPricingService()
    models = await svc.fetch_pricing_data()
    for m in models:
        assert m.pricing_model == "subscription", f"{m.model_name} has wrong pricing_model"


@pytest.mark.asyncio
async def test_ide_service_providers_present():
    svc = IDEPricingService()
    models = await svc.fetch_pricing_data()
    providers = {m.provider for m in models}
    assert "GitHub Copilot" in providers
    assert "Cursor" in providers
    assert "Windsurf" in providers
    assert "JetBrains AI" in providers
    assert "Amazon Q Developer" in providers
    assert "Tabnine" in providers


@pytest.mark.asyncio
async def test_ide_service_copilot_tiers():
    svc = IDEPricingService()
    models = await svc.fetch_pricing_data()
    copilot = [m for m in models if m.provider == "GitHub Copilot"]
    assert len(copilot) == 3
    names = {m.model_name for m in copilot}
    assert "copilot-individual" in names
    assert "copilot-business" in names
    assert "copilot-enterprise" in names


@pytest.mark.asyncio
async def test_ide_service_cursor_tiers():
    svc = IDEPricingService()
    models = await svc.fetch_pricing_data()
    cursor = [m for m in models if m.provider == "Cursor"]
    assert len(cursor) == 3


@pytest.mark.asyncio
async def test_ide_service_inline_completion_flags():
    svc = IDEPricingService()
    models = await svc.fetch_pricing_data()
    # All native IDE tools should support inline completion
    ide_tools = [m for m in models if m.ide_native]
    assert all(m.supports_inline_completion for m in ide_tools)


@pytest.mark.asyncio
async def test_ide_service_use_cases_nonempty():
    svc = IDEPricingService()
    models = await svc.fetch_pricing_data()
    for m in models:
        assert m.use_cases, f"{m.model_name} has no use_cases"


@pytest.mark.asyncio
async def test_ide_service_positive_costs():
    svc = IDEPricingService()
    models = await svc.fetch_pricing_data()
    for m in models:
        assert m.cost_per_input_token >= 0
        assert m.cost_per_output_token >= 0


@pytest.mark.asyncio
async def test_ide_service_free_tiers_exist():
    svc = IDEPricingService()
    models = await svc.fetch_pricing_data()
    free = [m for m in models if m.subscription_monthly_usd == 0.0]
    assert len(free) >= 3, "Expected at least 3 free-tier IDE tools"


# ---------------------------------------------------------------------------
# RouterConstraints — exclude_reasoning_models
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_exclude_reasoning_models_removes_o1():
    router = ModelRouter(_make_aggregator())
    with __import__("unittest.mock", fromlist=["patch"]).patch(
        "src.services.router.enrich_models", AsyncMock(side_effect=lambda x: x)
    ):
        result = await router.get_optimal_model(
            RouterConstraints(exclude_reasoning_models=True)
        )
    assert result is not None
    assert not result.recommended.is_reasoning_model


@pytest.mark.asyncio
async def test_exclude_reasoning_models_false_keeps_o1():
    router = ModelRouter(_make_aggregator())
    with __import__("unittest.mock", fromlist=["patch"]).patch(
        "src.services.router.enrich_models", AsyncMock(side_effect=lambda x: x)
    ):
        result = await router.get_optimal_model(
            RouterConstraints(min_quality_score=91, exclude_reasoning_models=False)
        )
    # o1-preview (quality=92) should be reachable
    assert result is not None


@pytest.mark.asyncio
async def test_exclude_reasoning_all_models_are_reasoning_returns_none():
    only_reasoning = [
        _pm("o1", "openai", 0.001, 0.003, quality=92, is_reasoning=True),
    ]
    router = ModelRouter(_make_aggregator(models=only_reasoning))
    with __import__("unittest.mock", fromlist=["patch"]).patch(
        "src.services.router.enrich_models", AsyncMock(side_effect=lambda x: x)
    ):
        result = await router.get_optimal_model(
            RouterConstraints(exclude_reasoning_models=True)
        )
    assert result is None


# ---------------------------------------------------------------------------
# RouterConstraints — prefer_low_latency
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_prefer_low_latency_boosts_fast_model():
    """With prefer_low_latency, the 250 ms gpt-4o-mini should beat 800 ms claude-opus
    even though claude-opus has a higher quality score."""
    # Narrow the field to just these two to make the assertion deterministic
    low_latency_models = [
        _pm("gpt-4o-mini", "openai",    0.00000015, 0.0000006, quality=72, latency_ms=250, use_cases=["chat"], speed="measured"),
        _pm("claude-opus",  "anthropic", 0.000015,   0.000075,  quality=90, latency_ms=800, use_cases=["chat"], speed="measured"),
    ]
    router = ModelRouter(_make_aggregator(models=low_latency_models))
    with __import__("unittest.mock", fromlist=["patch"]).patch(
        "src.services.router.enrich_models", AsyncMock(side_effect=lambda x: x)
    ):
        result = await router.get_optimal_model(
            RouterConstraints(prefer_low_latency=True)
        )
    assert result is not None
    assert result.recommended.model_name == "gpt-4o-mini"
    # Without the preference, 72 is not within 10% of 90
    assert (await _recommend(low_latency_models)).recommended.model_name == "claude-opus"


async def _pick(constraints, speed):
    """A slightly better slow model against a fast one, with speeds of the given kind."""
    models = [
        _pm("slow", "openai", 0.000001, 0.000001, quality=80, latency_ms=2500, use_cases=["code"], speed=speed),
        _pm("fast", "openai", 0.000001, 0.000001, quality=75, latency_ms=100, use_cases=["code"], speed=speed),
    ]
    with _patched_enrich():
        return await ModelRouter(_make_aggregator(models=models)).get_optimal_model(constraints)


@pytest.mark.asyncio
@pytest.mark.parametrize("constraints", [
    RouterConstraints(prefer_low_latency=True), RouterConstraints(task_type="code_completion"),
])
async def test_estimated_latency_never_changes_a_pick(constraints):
    assert (await _pick(constraints, "estimate")).recommended.model_name == "slow"
    assert (await _pick(constraints, "measured")).recommended.model_name == "fast"


@pytest.mark.asyncio
async def test_reason_says_when_latency_was_not_measured():
    prefer = RouterConstraints(prefer_low_latency=True)
    estimated = (await _pick(prefer, "estimate")).reason
    assert "latency not measured" in estimated and "ms" not in estimated
    assert "latency=100ms (measured)" in (await _pick(prefer, "measured")).reason


@pytest.mark.asyncio
async def test_prefer_low_latency_false_returns_result():
    router = ModelRouter(_make_aggregator())
    with __import__("unittest.mock", fromlist=["patch"]).patch(
        "src.services.router.enrich_models", AsyncMock(side_effect=lambda x: x)
    ):
        result = await router.get_optimal_model(RouterConstraints(prefer_low_latency=False))
    assert result is not None


# ---------------------------------------------------------------------------
# RouterConstraints — ide_context
# ---------------------------------------------------------------------------

def _patched_enrich():
    return __import__("unittest.mock", fromlist=["patch"]).patch(
        "src.services.router.enrich_models", AsyncMock(side_effect=lambda x: x)
    )


async def _recommend(models, **kwargs):
    router = ModelRouter(_make_aggregator(models=models))
    with _patched_enrich():
        return await router.get_optimal_model(RouterConstraints(**kwargs))


def _names(result):
    return {result.recommended.model_name} | {a.model_name for a in result.alternatives}


@pytest.mark.asyncio
@pytest.mark.parametrize("key", ["client", "ide_context"])
async def test_client_copilot_restricts_then_prefers_native_plan(key):
    """A recognised client restricts first; the native plan still wins inside the set."""
    models = [
        _pm("gpt-4o",      "openai",         0.000005, 0.000015, quality=87, use_cases=["code"]),
        _pm("copilot-pro", "github copilot", 0.000008, 0.000015, quality=70, use_cases=["code", "inline"], ide_native=True),
        _pm("cursor-pro",  "cursor",         0.000001, 0.000001, quality=99, use_cases=["code"], ide_native=True),
        _pm("codestral",   "Mistral AI",     0.0000001, 0.0000001, quality=95, use_cases=["code"]),
    ]
    result = await _recommend(models, **{key: "copilot"})
    assert result.recommended.provider.lower() == "github copilot"
    assert "codestral" not in _names(result)
    assert "cursor-pro" not in _names(result)
    assert result.client_id == "github_copilot"
    assert result.runnable_models == 2


@pytest.mark.asyncio
async def test_client_cursor_restricts_then_prefers_native_plan():
    models = [
        _pm("gpt-4o",      "openai", 0.000005, 0.000015, quality=87, use_cases=["code"]),
        _pm("cursor-pro",  "cursor", 0.000008, 0.000015, quality=75, use_cases=["code", "agentic"], ide_native=True),
        _pm("copilot-pro", "github copilot", 0.000001, 0.000001, quality=99, use_cases=["code"], ide_native=True),
        _pm("codestral",   "Mistral AI", 0.0000001, 0.0000001, quality=95, use_cases=["code"]),
    ]
    result = await _recommend(models, client="Cursor")
    assert result.recommended.provider.lower() == "cursor"
    assert _names(result) == {"cursor-pro", "gpt-4o"}


@pytest.mark.asyncio
async def test_client_claude_code_only_anthropic():
    models = [
        _pm("claude-sonnet-5-5", "Anthropic", 0.000003, 0.000015, quality=90, use_cases=["code"]),
        _pm("codestral", "Mistral AI", 0.0000001, 0.0000001, quality=95, use_cases=["code"]),
        _pm("llama", "Together AI", 0.0000001, 0.0000001, quality=95, use_cases=["code"]),
    ]
    result = await _recommend(models, client="Claude Code")
    assert result.recommended.model_name == "claude-sonnet-5-5"
    assert result.alternatives == []


@pytest.mark.asyncio
async def test_client_with_nothing_runnable_returns_none():
    models = [_pm("codestral", "Mistral AI", 0.0000001, 0.0000001, quality=95, use_cases=["code"])]
    assert await _recommend(models, client="claude_code") is None


@pytest.mark.asyncio
async def test_ide_context_unknown_value_does_not_crash():
    """An unrecognised hint changes nothing: identical to the plain call."""
    plain = await _recommend(SAMPLE_MODELS)
    unknown = await _recommend(SAMPLE_MODELS, ide_context="nonexistent_ide")
    assert unknown is not None
    assert unknown.recommended.model_name == plain.recommended.model_name
    assert [a.model_name for a in unknown.alternatives] == [a.model_name for a in plain.alternatives]
    assert unknown.client_id is None
    assert unknown.runnable_models is None


@pytest.mark.asyncio
async def test_ide_context_none_no_boost():
    """No ide_context → result should be the same as a plain call."""
    router = ModelRouter(_make_aggregator())
    with _patched_enrich():
        result_plain = await router.get_optimal_model(RouterConstraints())
        result_no_ctx = await router.get_optimal_model(RouterConstraints(ide_context=None))
    assert result_plain is not None
    assert result_no_ctx is not None
    assert result_plain.recommended.model_name == result_no_ctx.recommended.model_name


@pytest.mark.asyncio
async def test_open_menu_client_excludes_subscription_plans():
    models = [
        _pm("gpt-4o", "openai", 0.000005, 0.000015, quality=87, use_cases=["code"]),
        _pm("cursor-pro", "cursor", 0.000001, 0.000001, quality=99, use_cases=["code"], ide_native=True),
    ]
    models[1].pricing_model = "subscription"
    models[1].subscription_monthly_usd = 20.0
    result = await _recommend(models, client="aider")
    assert _names(result) == {"gpt-4o"}


# ---------------------------------------------------------------------------
# Reason string reflects new constraint signals
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_reason_mentions_ide_context():
    router = ModelRouter(_make_aggregator())
    with __import__("unittest.mock", fromlist=["patch"]).patch(
        "src.services.router.enrich_models", AsyncMock(side_effect=lambda x: x)
    ):
        result = await router.get_optimal_model(RouterConstraints(ide_context="cursor"))
    assert result is not None
    assert "client=cursor" in result.reason
    assert "restricted to Cursor" in result.reason


@pytest.mark.asyncio
async def test_reason_mentions_reasoning_excluded():
    router = ModelRouter(_make_aggregator())
    with __import__("unittest.mock", fromlist=["patch"]).patch(
        "src.services.router.enrich_models", AsyncMock(side_effect=lambda x: x)
    ):
        result = await router.get_optimal_model(RouterConstraints(exclude_reasoning_models=True))
    assert result is not None
    assert "reasoning models excluded" in result.reason


@pytest.mark.asyncio
async def test_reason_shows_subscription_for_ide_tool():
    ide_models = [
        _pm("copilot-pro", "github copilot", 0.0005, 0.001, quality=70,
            use_cases=["code"]),
    ]
    # Give it a subscription_monthly_usd so the reason branch triggers
    ide_models[0].pricing_model = "subscription"
    ide_models[0].subscription_monthly_usd = 19.0

    router = ModelRouter(_make_aggregator(models=ide_models))
    with __import__("unittest.mock", fromlist=["patch"]).patch(
        "src.services.router.enrich_models", AsyncMock(side_effect=lambda x: x)
    ):
        result = await router.get_optimal_model(RouterConstraints())
    assert result is not None
    assert "subscription=$19.0/mo" in result.reason
