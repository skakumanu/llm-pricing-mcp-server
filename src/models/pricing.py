"""Pydantic models for pricing data validation."""
from pydantic import BaseModel, Field, ConfigDict, computed_field, model_validator
from typing import Any, Dict, Literal, Optional, List
from datetime import date, datetime, UTC

from src.services.cost_calculator import CACHED_TOO_LARGE, MAX_COMPARE_MODELS

# A hand-maintained price older than this is flagged stale. Providers change
# per-token rates often enough that a quarter-old number should not be trusted
# silently for budgeting.
PRICE_STALE_AFTER_DAYS = 90
# Same limit for who-can-use-it entries (src/services/model_access.py), also read by hand.
ACCESS_STALE_AFTER_DAYS = 90
# The largest model called small here (src/services/model_sizes.py says why).
SMALL_MAX_BILLION = 15


def usd_per_1m(cost_per_token: float) -> float:
    """A price for one token as USD per million tokens. Rounded, or 1e-07 times a million is 0.09999999999999999."""
    return round(cost_per_token * 1_000_000, 6)


class TokenVolumePrice(BaseModel):
    """Price breakdown for a specific token volume."""

    input_cost: float = Field(..., description="Cost for input tokens in USD")
    output_cost: float = Field(..., description="Cost for output tokens in USD")
    total_cost: float = Field(..., description="Total cost (50/50 input/output split) in USD")


# ---------------------------------------------------------------------------
# v1.76.0 — local-currency presentation. Every field below is ADDITIVE and is
# omitted from the serialised response entirely (not emitted as null) when no
# conversion is active, so a request with no currency/country and no detected
# country produces exactly the pre-v1.76.0 payload. The canonical USD fields
# are never renamed, moved or re-denominated; converted figures live under
# ``local_*`` keys carrying their own ``currency``.
# ---------------------------------------------------------------------------

def _omit_none(v) -> bool:
    return v is None


class CurrencyConversion(BaseModel):
    """How the ``local_*`` figures in a response were derived from USD."""

    currency: str = Field(..., description="ISO-4217 code the local_* figures are denominated in")
    base_currency: str = Field("USD", description="Currency the canonical figures are in (always USD)")
    rate: float = Field(..., description="USD -> currency rate applied (1.0 when currency is USD)")
    rate_as_of: Optional[str] = Field(None, description="ISO date (YYYY-MM-DD) the rate was captured")
    rate_age_days: Optional[int] = Field(None, description="Days since the rate was captured")
    rate_is_stale: bool = Field(False, description="True when the rate is older than 7 days")
    rate_source: Optional[str] = Field(None, description="Where the rate table came from")
    rate_placeholder: bool = Field(
        False, description="True while the vendored table is the authored placeholder, not a refreshed one"
    )
    country: Optional[str] = Field(None, description="ISO-3166 alpha-2 country the request resolved to, if any")
    country_source: Optional[str] = Field(
        None, description="'query' | 'header' | 'platform_header' | 'ip' — how the country was obtained"
    )
    currency_source: str = Field(
        ..., description="'query' | 'header' | 'country' | 'default' — how the currency was chosen"
    )
    fallback_to_usd: bool = Field(
        False, description="True when a country/currency was involved but USD had to be served instead"
    )
    fallback_reason: Optional[str] = Field(
        None, description="'country_not_mapped' | 'rates_unavailable' when fallback_to_usd is true"
    )
    note: str = Field(..., description="Disclaimer: converted amounts are indicative; providers bill in USD")


class LocalVolumePrice(BaseModel):
    """Converted price breakdown for a token volume, in the local currency."""

    input_cost: float = Field(..., description="Cost for input tokens in the local currency")
    output_cost: float = Field(..., description="Cost for output tokens in the local currency")
    total_cost: float = Field(..., description="Total cost (50/50 split) in the local currency")


class LocalPrices(BaseModel):
    """Converted per-token and per-1M prices for one model."""

    currency: str = Field(..., description="ISO-4217 code of these figures")
    cost_per_input_token: float = Field(
        ..., description="Per-token input price, full precision; never 0 by rounding"
    )
    cost_per_output_token: float = Field(
        ..., description="Per-token output price, full precision; never 0 by rounding"
    )
    cost_per_1m_input: float = Field(..., description="Input price per 1M tokens")
    cost_per_1m_output: float = Field(..., description="Output price per 1M tokens")
    cost_at_1m_tokens: LocalVolumePrice = Field(..., description="Cost for 1,000,000 tokens (50/50 split)")


class LocalCost(BaseModel):
    """A converted cost estimate."""

    currency: str = Field(..., description="ISO-4217 code of these figures")
    input_cost: float = Field(..., description="Cost for input tokens in the local currency")
    output_cost: float = Field(..., description="Cost for output tokens in the local currency")
    total_cost: float = Field(..., description="Total cost in the local currency")
    cost_per_1m_tokens: Optional[float] = Field(
        None, exclude_if=_omit_none, description="Blended cost per 1M tokens in the local currency"
    )


class LocalCostRange(BaseModel):
    """Min/max of a batch comparison in the local currency."""

    currency: str = Field(..., description="ISO-4217 code of these figures")
    min: float = Field(..., description="Cheapest total cost in the local currency")
    max: float = Field(..., description="Most expensive total cost in the local currency")


class LocalUseCaseCost(BaseModel):
    """Converted cost figures for a use-case entry (the tier itself stays USD-derived)."""

    currency: str = Field(..., description="ISO-4217 code of these figures")
    avg_cost_per_1m_tokens: float = Field(..., description="Average of input and output per 1M tokens, local currency")
    input_per_1m: float = Field(..., description="Input price per 1M tokens, local currency")
    output_per_1m: float = Field(..., description="Output price per 1M tokens, local currency")
    avg_cost_per_1m_tokens_usd: float = Field(..., description="The same average in USD (what the tier is based on)")


class LocaleResponse(BaseModel):
    """Response for GET /locale."""

    country: Optional[str] = Field(None, description="ISO-3166 alpha-2 country, or null when undetected")
    currency: str = Field(..., description="Currency the request resolved to")
    source: str = Field(..., description="'query' | 'header' | 'platform_header' | 'ip' | 'default'")
    fallback_to_usd: bool = Field(False, description="True when a country was found but its currency is unsupported")
    fallback_reason: Optional[str] = Field(None, description="Why USD was served instead, when fallback_to_usd")
    supported_currencies: List[str] = Field(..., description="The exact set of currencies the API accepts")


class ExchangeRatesResponse(BaseModel):
    """Response for GET /currency/rates."""

    base: str = Field(..., description="Base currency of the table (USD)")
    as_of: str = Field(..., description="ISO date the rates were captured")
    rate_age_days: int = Field(..., description="Days since as_of")
    stale: bool = Field(..., description="True when rate_age_days exceeds stale_after_days")
    stale_after_days: int = Field(..., description="Staleness threshold (7)")
    source: str = Field(..., description="Where the table came from")
    placeholder: bool = Field(..., description="True while the table is the authored placeholder")
    note: str = Field(..., description="Disclaimer: converted amounts are indicative; providers bill in USD")
    rates: dict = Field(..., description="USD -> currency rates for every supported code")
    zero_decimal: List[str] = Field(..., description="Currencies conventionally shown without minor units")


class ModelAccess(BaseModel):
    """Who can use a model and what its maker's safety checks block (v1.95.0)."""

    status: Literal["open", "restricted"] = Field(
        ..., description="'restricted' when only organizations the maker has approved can use the model"
    )
    note: str = Field(..., description="Who can use the model, in one sentence")
    blocked_topics: List[str] = Field(
        default_factory=list,
        description=(
            "Topics the maker says its safety checks can decline, including ordinary work close to them. "
            "Empty means none are recorded, not that nothing is blocked"
        ),
    )
    source: str = Field(..., description="The maker's page this was read from")
    as_of: str = Field(..., description="ISO date (YYYY-MM-DD) the page was read")

    @computed_field
    @property
    def is_stale(self) -> bool:
        """True when the page was read more than 90 days ago."""
        return (datetime.now(UTC).date() - date.fromisoformat(self.as_of)).days > ACCESS_STALE_AFTER_DAYS


class ModelSize(BaseModel):
    """How many parameters a model has, read on its maker's page (v1.114.0). Recorded for small models only."""

    billion_parameters: float = Field(..., description="Total parameters in billions, to one decimal")
    source: str = Field(..., description="The maker's page this was read from")
    read_on: str = Field(..., description="ISO date (YYYY-MM-DD) the page was read")

    @computed_field
    @property
    def is_small(self) -> bool:
        """True for a model of up to 15 billion parameters."""
        return self.billion_parameters <= SMALL_MAX_BILLION


class QualitySource(BaseModel):
    """The published result a quality score comes from (v1.96.0)."""

    name: str = Field(..., description="Who published it and what it is")
    model: str = Field(..., description="The model's name there, which can name a dated version")
    value: float = Field(..., description="The published value; quality_score is half of it")
    url: str = Field(..., description="Where it is published")
    as_of: str = Field(..., description="ISO date (YYYY-MM-DD) of the published data")


class SpeedMeasurement(BaseModel):
    """The timed requests behind a measured speed (v1.97.0).

    latency_ms is then the wait for the first word of the answer, and throughput is billed output
    tokens per second over the whole answer, waiting included. Both are medians.
    """

    measured_on: str = Field(..., description="ISO date (YYYY-MM-DD) of the tests")
    tests: int = Field(..., description="How many requests were timed")


class TaskCostLevel(BaseModel):
    """One model's published result at one effort level."""

    effort: Literal["low", "medium", "high", "xhigh", "max"] = Field(..., description="Effort level, the maker's name")
    cost_usd: float = Field(..., description="Average cost of one attempt at a task, finished or not")
    score: float = Field(..., description="The test's score at this level")


class TaskCosts(BaseModel):
    """What one attempt at a task cost in a published test (v1.98.0). Compare only within the same test."""

    test: str = Field(..., description="The test and its version")
    measures: str = Field(..., description="What the tasks are")
    cost_basis: str = Field(..., description="What the cost counts")
    score_meaning: str = Field(..., description="What the score means")
    credit: str = Field(..., description="Who ran and who published the test")
    url: str = Field(..., description="Where the result is published")
    published_on: str = Field(..., description="ISO date (YYYY-MM-DD) of publication")
    levels: List[TaskCostLevel] = Field(..., description="Results from the lowest effort to the highest")


class PriceRules(BaseModel):
    """The maker's own rules that change what a request costs (v1.124.0). The _x values multiply the normal price."""

    long_prompt_from: Optional[int] = Field(
        None, description="A prompt of this many tokens or more pays the long prompt prices; null when there are none"
    )
    long_input_x: float = Field(1, description="Long prompt: input price, reused input included, times this")
    long_output_x: float = Field(1, description="Long prompt: output price for the whole request, times this")
    batch_x: Optional[float] = Field(
        None, description="Batch job, answers come later: every price times this; null when we have read no batch price"
    )
    batch_cached_x: Optional[float] = Field(
        None, description="Batch job: reused input price times this, when it differs from batch_x"
    )
    url: str = Field(..., description="The maker's page the rules were read on")
    read_on: str = Field(..., description="ISO date (YYYY-MM-DD) on which they were read")


class PricingMetrics(BaseModel):
    """Metrics for a specific LLM model."""

    model_config = ConfigDict(protected_namespaces=())

    model_name: str = Field(..., description="Name of the LLM model")
    provider: str = Field(..., description="Provider of the model (e.g., OpenAI, Anthropic)")
    cost_per_input_token: float = Field(..., description="Cost per input token in USD")
    cost_per_output_token: float = Field(..., description="Cost per output token in USD")
    throughput: Optional[float] = Field(
        None, description="Tokens per second; an estimate unless speed_source_kind is 'measured'"
    )
    latency_ms: Optional[float] = Field(
        None, description="Latency in milliseconds; an estimate unless speed_source_kind is 'measured'"
    )
    # v1.94.0 — where throughput / latency_ms came from. A provider service only knows
    # presets, so the default is 'estimate'; speed_measurements.attach_speeds sets
    # 'measured' (v1.97.0). Anything that ranks or picks a model must read
    # measured_latency_ms / measured_throughput below, never the raw fields.
    speed_source_kind: Literal["estimate", "measured"] = Field(
        "estimate",
        description=(
            "'measured' when throughput and latency_ms come from timed requests to this model; "
            "'estimate' when they are presets. Estimates are shown but never rank or pick a model."
        ),
    )
    speed_measurement: Optional[SpeedMeasurement] = Field(
        None, exclude_if=_omit_none, description="When and how often the speed was tested; omitted for an estimate",
    )
    context_window: Optional[int] = Field(None, description="Maximum context window size")
    # v1.94.0 — this model's own price for reused (cached) input.
    cost_per_cached_input_token: Optional[float] = Field(
        None,
        description=(
            "Cost per reused (cached) input token in USD, from the reference registry; "
            "null when no cached price is published for this model and provider"
        ),
    )
    currency: str = Field(default="USD", description="Currency for pricing (default: USD)")
    unit: str = Field(default="per_1k_tokens", description="Unit for pricing (default: per 1k tokens)")
    source: Optional[str] = Field(None, description="Source of the pricing data (e.g., API, documentation)")
    last_updated: datetime = Field(default_factory=lambda: datetime.now(UTC), description="Last update timestamp")
    # Use case information
    use_cases: Optional[List[str]] = Field(None, description="List of ideal use cases for this model")
    strengths: Optional[List[str]] = Field(None, description="Key strengths of this model")
    best_for: Optional[str] = Field(None, description="Quick summary of what this model is best for")
    # Quality / value
    quality_score: Optional[float] = Field(
        None, description="Quality 0-100, half the Epoch Capabilities Index; null when no source covers the model"
    )
    quality_source: Optional[QualitySource] = Field(
        None, exclude_if=_omit_none, description="Where quality_score comes from; omitted when there is no score",
    )
    # Capability flags
    supports_vision: bool = Field(False, description="Whether the model supports image/vision input")
    supports_function_calling: bool = Field(False, description="Whether the model supports function/tool calling")
    supports_json_mode: bool = Field(False, description="Whether the model supports structured JSON output mode")
    batch_available: bool = Field(False, description="Whether batch processing API is available for this model")
    is_reasoning_model: bool = Field(False, description="Whether this is a reasoning/thinking model (e.g., o1, R1)")
    # IDE and subscription fields
    pricing_model: str = Field(
        default="per_token",
        description="Pricing model type: 'per_token', 'subscription', or 'hybrid'",
    )
    subscription_monthly_usd: Optional[float] = Field(
        None,
        description="Monthly subscription cost in USD (for subscription-based tools like Copilot, Cursor)",
    )
    supports_inline_completion: bool = Field(
        False,
        description="Whether the model/tool supports real-time inline code completion",
    )
    ide_native: bool = Field(
        False,
        description="Whether this is an IDE-native tool (GitHub Copilot, Cursor, Windsurf, etc.)",
    )
    # Price provenance — when this model's per-token price was last confirmed against
    # the provider's published rates. Prices are maintained by hand, so this is the
    # honest signal for how much to trust a number.
    price_as_of: Optional[str] = Field(
        None,
        description="ISO date (YYYY-MM-DD) when this price was last confirmed against the provider",
    )
    price_confirmed: bool = Field(
        True,
        description=(
            "False when the model is known to exist but its per-token price has not been "
            "confirmed. Such models are listed for discoverability but excluded from cost "
            "ranking and budget math, so an unknown price is never mistaken for a cheap one."
        ),
    )
    retired_on: Optional[str] = Field(
        None,
        description=(
            "ISO date (YYYY-MM-DD) on which the provider shut this model down, per the "
            "reference registry. Set automatically once the date has passed; such a model is "
            "withheld from cost math (price_confirmed=False) and listed only so the retirement "
            "is visible and the weekly audit can remove it."
        ),
    )
    # v1.75.0 — where a usable price came from. ``price_confirmed`` keeps meaning
    # "has a usable price" so every consumer keeps working; this carries the
    # provider-vs-registry distinction in a machine-readable form. A
    # registry-sourced price is eligible for estimates, comparisons and routing,
    # but is never counted as provider-confirmed in get_data_quality.
    price_source_kind: Literal["provider", "registry"] = Field(
        "provider",
        description=(
            "'provider' when the price was confirmed against the provider's own published "
            "rate card; 'registry' when it was taken from the reference price registry "
            "(see registry_key) and has not been hand-verified against the provider."
        ),
    )
    registry_key: Optional[str] = Field(
        None,
        description="The reference registry's key this price was taken from, when price_source_kind is 'registry'",
    )
    # v1.107.0 — set only while the served price is the one read on the provider's own page.
    price_page_url: Optional[str] = Field(
        None, exclude_if=_omit_none,
        description="The provider's own pricing page, where this price was read; omitted when we have not seen it there",
    )
    price_page_read_on: Optional[str] = Field(
        None, exclude_if=_omit_none,
        description="ISO date (YYYY-MM-DD) on which this price was read on price_page_url",
    )
    # v1.95.0 — omitted when nobody has recorded who can use the model.
    access: Optional[ModelAccess] = Field(
        None,
        exclude_if=_omit_none,
        description="Who can use this model and what is blocked; omitted when not recorded",
    )
    size: Optional[ModelSize] = Field(
        None, exclude_if=_omit_none,
        description="Total parameters, recorded for small models only; omitted when not recorded",
    )
    task_costs: Optional[List[TaskCosts]] = Field(
        None, exclude_if=_omit_none,
        description="Published cost of one attempt at a task by effort level; omitted when none is published",
    )
    # v1.124.0 — set only while the served price is the one the rules were read next to.
    price_rules: Optional[PriceRules] = Field(
        None, exclude_if=_omit_none,
        description="Long prompt and batch prices from the maker's own page; omitted when we have not read them",
    )
    # v1.76.0 — present only when a non-default locale is active for the request.
    local_prices: Optional[LocalPrices] = Field(
        None,
        exclude_if=_omit_none,
        description="Converted prices in the requested/detected currency; omitted when none is active",
    )

    @property
    def measured_latency_ms(self) -> Optional[float]:
        """latency_ms when it was measured, else None. The only latency a ranking may use."""
        return self.latency_ms if self.speed_source_kind == "measured" else None

    @property
    def measured_throughput(self) -> Optional[float]:
        """throughput when it was measured, else None. The only throughput a ranking may use."""
        return self.throughput if self.speed_source_kind == "measured" else None

    @computed_field
    @property
    def input_per_1m_usd(self) -> float:
        """USD per million input tokens: cost_per_input_token times 1,000,000."""
        return usd_per_1m(self.cost_per_input_token)

    @computed_field
    @property
    def output_per_1m_usd(self) -> float:
        """USD per million output tokens: cost_per_output_token times 1,000,000."""
        return usd_per_1m(self.cost_per_output_token)

    @computed_field
    @property
    def price_age_days(self) -> Optional[int]:
        """Days since the price was last confirmed. None when unknown."""
        if not self.price_as_of:
            return None
        try:
            confirmed = date.fromisoformat(self.price_as_of)
        except (ValueError, TypeError):
            return None
        return max(0, (datetime.now(UTC).date() - confirmed).days)

    @computed_field
    @property
    def price_is_stale(self) -> bool:
        """True when the price is older than the staleness threshold, or undated.

        An undated price counts as stale: unknown provenance is not a clean bill
        of health, and callers making budget decisions should see that.
        """
        age = self.price_age_days
        if age is None:
            return True
        return age > PRICE_STALE_AFTER_DAYS

    @computed_field
    @property
    def quality_value_score(self) -> Optional[float]:
        """Quality per dollar: quality_score / average_cost_per_1M_tokens."""
        if self.quality_score is None:
            return None
        cost_1m = (self.cost_per_input_token + self.cost_per_output_token) / 2 * 1_000_000
        return round(self.quality_score / max(cost_1m, 1e-9), 4)

    @computed_field
    @property
    def cost_at_10k_tokens(self) -> TokenVolumePrice:
        """Calculate cost for 10,000 tokens (small volume)."""
        input_cost = self.cost_per_input_token * 10000
        output_cost = self.cost_per_output_token * 10000
        total_cost = (input_cost + output_cost) / 2  # 50/50 split
        return TokenVolumePrice(
            input_cost=round(input_cost, 4),
            output_cost=round(output_cost, 4),
            total_cost=round(total_cost, 4)
        )

    @computed_field
    @property
    def cost_at_100k_tokens(self) -> TokenVolumePrice:
        """Calculate cost for 100,000 tokens (medium volume)."""
        input_cost = self.cost_per_input_token * 100000
        output_cost = self.cost_per_output_token * 100000
        total_cost = (input_cost + output_cost) / 2  # 50/50 split
        return TokenVolumePrice(
            input_cost=round(input_cost, 4),
            output_cost=round(output_cost, 4),
            total_cost=round(total_cost, 4)
        )

    @computed_field
    @property
    def cost_at_1m_tokens(self) -> TokenVolumePrice:
        """Calculate cost for 1,000,000 tokens (large volume)."""
        input_cost = self.cost_per_input_token * 1000000
        output_cost = self.cost_per_output_token * 1000000
        total_cost = (input_cost + output_cost) / 2  # 50/50 split
        return TokenVolumePrice(
            input_cost=round(input_cost, 2),
            output_cost=round(output_cost, 2),
            total_cost=round(total_cost, 2)
        )

    @computed_field
    @property
    def estimated_time_1m_tokens(self) -> Optional[float]:
        """Time to process 1M tokens based on throughput, in seconds.

        As good as the throughput it divides by: a guess unless speed_source_kind is 'measured'.
        """
        if self.throughput and self.throughput > 0:
            return round(1000000 / self.throughput, 2)
        return None


class ProviderStatusInfo(BaseModel):
    """Provider availability status information."""

    provider_name: str = Field(..., description="Name of the provider")
    is_available: bool = Field(..., description="Whether the provider is currently available")
    error_message: Optional[str] = Field(None, description="Error message if provider is unavailable")
    models_count: int = Field(default=0, description="Number of models returned by this provider")


class PricingResponse(BaseModel):
    """Response model for pricing endpoint."""

    models: List[PricingMetrics] = Field(..., description="List of model pricing information")
    total_models: int = Field(..., description="Total number of models returned")
    provider_status: List[ProviderStatusInfo] = Field(default_factory=list, description="Status of each provider")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC), description="Response timestamp")
    currency_conversion: Optional[CurrencyConversion] = Field(
        None, exclude_if=_omit_none, description="Present when models[].local_prices is populated"
    )


class EndpointInfo(BaseModel):
    """Endpoint information with method and description."""

    path: str = Field(..., description="Endpoint path")
    method: str = Field(..., description="HTTP method (GET, POST, etc.)")
    description: str = Field(..., description="Brief description of endpoint")


class ServerInfo(BaseModel):
    """Server information model."""

    name: str = Field(..., description="Server name")
    version: str = Field(..., description="Server version")
    description: str = Field(..., description="Server description")
    endpoints: List[EndpointInfo] = Field(..., description="Available API endpoints with methods")
    sample_models: List[str] = Field(default_factory=list, description="Sample model names for testing")
    quick_start_guide: str = Field(
        default="Visit /docs for interactive API documentation",
        description="Quick start guidance"
    )


class RequestExtras(BaseModel):
    """What else is on the bill of a request, beside its input and its answer (v1.124.0). All optional."""

    thinking_tokens: int = Field(
        0, ge=0, description="Tokens the model thinks before it answers, billed as output. Leave out if output_tokens has them"
    )
    cached_input_tokens: int = Field(
        0, ge=0, description="The part of input_tokens that was sent before and is billed at the price for reused input"
    )
    batch: bool = Field(False, description="Send it as a batch job: the answers come later, often at half the price")

    @model_validator(mode="after")
    def _reused_input_is_input(self):
        if self.cached_input_tokens > self.input_tokens:
            raise ValueError(CACHED_TOO_LARGE)
        return self


class CostEstimateRequest(RequestExtras):
    """Request model for cost estimation endpoint."""

    model_config = ConfigDict(json_schema_extra={"examples": [
        {"model_name": "claude-haiku-5-5", "input_tokens": 2_000_000, "output_tokens": 500_000}
    ]})

    model_name: str = Field(..., description="Name of the LLM model")
    input_tokens: int = Field(..., ge=0, description="Number of input tokens")
    output_tokens: int = Field(..., ge=0, description="Number of output tokens")


class ProviderCostOption(BaseModel):
    """One provider's cost for a model that several providers sell (v1.93.0)."""

    provider: str = Field(..., description="Provider name")
    input_cost: float = Field(..., description="Cost for input tokens in USD")
    output_cost: float = Field(..., description="Cost for output tokens in USD")
    total_cost: float = Field(..., description="Total cost in USD")
    local_cost: Optional[LocalCost] = Field(
        None, exclude_if=_omit_none, description="The same costs in the requested/detected currency"
    )


class CostEstimateResponse(BaseModel):
    """Response model for cost estimation endpoint."""

    model_name: str = Field(..., description="Name of the LLM model")
    provider: str = Field(..., description="Provider of the model")
    input_tokens: int = Field(..., description="Number of input tokens")
    output_tokens: int = Field(..., description="Number of output tokens")
    input_cost: float = Field(..., description="Cost for input tokens in USD")
    output_cost: float = Field(..., description="Cost for output tokens in USD")
    total_cost: float = Field(..., description="Total cost in USD")
    thinking_cost: float = Field(0, description="The part of output_cost that is thinking, in USD")
    assumes: List[str] = Field(default_factory=list, description="What the figure counts and leaves out, in plain words")
    currency: str = Field(default="USD", description="Currency for cost")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC), description="Calculation timestamp")
    local_cost: Optional[LocalCost] = Field(
        None, exclude_if=_omit_none, description="The same estimate in the requested/detected currency"
    )
    currency_conversion: Optional[CurrencyConversion] = Field(
        None, exclude_if=_omit_none, description="Present when local_cost is populated"
    )
    provider_options: Optional[List[ProviderCostOption]] = Field(
        None, exclude_if=_omit_none,
        description="Every provider's cost for this model, cheapest first; present when several providers sell it",
    )


class BatchCostEstimateRequest(RequestExtras):
    """Request model for batch cost estimation (compare multiple models)."""

    model_config = ConfigDict(json_schema_extra={"examples": [
        {"model_names": ["claude-haiku-5-5", "gemini-helium"], "input_tokens": 2_000_000, "output_tokens": 500_000}
    ]})

    model_names: List[str] = Field(
        ..., min_length=1, max_length=MAX_COMPARE_MODELS,
        description=f"List of LLM model names to compare (1-{MAX_COMPARE_MODELS})",
    )
    input_tokens: int = Field(..., ge=0, description="Number of input tokens")
    output_tokens: int = Field(..., ge=0, description="Number of output tokens")


class ModelCostComparison(BaseModel):
    """Cost comparison for a single model."""

    model_name: str = Field(..., description="Name of the LLM model")
    provider: str = Field(..., description="Provider of the model")
    input_cost: float = Field(..., description="Cost for input tokens in USD")
    output_cost: float = Field(..., description="Cost for output tokens in USD")
    total_cost: float = Field(..., description="Total cost in USD")
    cost_per_1m_tokens: float = Field(..., description="Estimated cost per 1M tokens (average of input/output)")
    thinking_cost: float = Field(0, description="The part of output_cost that is thinking, in USD")
    assumes: List[str] = Field(default_factory=list, description="What is different for this model, in plain words")
    is_available: bool = Field(default=True, description="Whether the model pricing was found")
    error_message: Optional[str] = Field(None, description="Error message if model not found")
    local_cost: Optional[LocalCost] = Field(
        None, exclude_if=_omit_none, description="The same costs in the requested/detected currency"
    )
    provider_options: Optional[List[ProviderCostOption]] = Field(
        None, exclude_if=_omit_none,
        description="Every provider's cost for this model, cheapest first; present when several providers sell it",
    )


class BatchCostEstimateResponse(BaseModel):
    """Response model for batch cost estimation endpoint."""

    input_tokens: int = Field(..., description="Number of input tokens used for comparison")
    output_tokens: int = Field(..., description="Number of output tokens used for comparison")
    models: List[ModelCostComparison] = Field(..., description="Cost comparison for each model")
    assumes: List[str] = Field(default_factory=list, description="What every figure counts and leaves out")
    cheapest_model: Optional[str] = Field(None, description="Name of the cheapest model")
    most_expensive_model: Optional[str] = Field(None, description="Name of the most expensive model")
    cost_range: Optional[dict] = Field(None, description="Min and max costs across all models")
    currency: str = Field(default="USD", description="Currency for costs")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC), description="Calculation timestamp")
    local_cost_range: Optional[LocalCostRange] = Field(
        None, exclude_if=_omit_none, description="cost_range in the requested/detected currency"
    )
    currency_conversion: Optional[CurrencyConversion] = Field(
        None, exclude_if=_omit_none, description="Present when models[].local_cost is populated"
    )


class PerformanceMetrics(BaseModel):
    """Performance metrics for an LLM model."""

    model_config = ConfigDict(protected_namespaces=())

    model_name: str = Field(..., description="Name of the LLM model")
    provider: str = Field(..., description="Provider of the model")
    throughput: Optional[float] = Field(
        None, description="Tokens per second; an estimate unless speed_source_kind is 'measured'"
    )
    latency_ms: Optional[float] = Field(
        None, description="Latency in milliseconds; an estimate unless speed_source_kind is 'measured'"
    )
    speed_source_kind: Literal["estimate", "measured"] = Field(
        "estimate", description="Where throughput and latency_ms came from; estimates never rank a model"
    )
    speed_measurement: Optional[SpeedMeasurement] = Field(
        None, exclude_if=_omit_none, description="When and how often the speed was tested; omitted for an estimate",
    )
    context_window: Optional[int] = Field(None, description="Maximum context window size")
    cost_per_input_token: float = Field(..., description="Cost per input token in USD")
    cost_per_output_token: float = Field(..., description="Cost per output token in USD")
    performance_score: Optional[float] = Field(
        None, description="Throughput per dollar; null until the model's speed has been measured"
    )
    value_score: Optional[float] = Field(
        None,
        description=(
            "Context size divided by price. It ignores quality: use GET /pick to choose a model, "
            "or quality_value_score in GET /pricing"
        ),
    )
    quality_score: Optional[float] = Field(
        None, description="Quality 0-100, half the Epoch Capabilities Index; null when no source covers the model"
    )
    quality_source: Optional[QualitySource] = Field(
        None, exclude_if=_omit_none, description="Where quality_score comes from; omitted when there is no score",
    )
    access: Optional[ModelAccess] = Field(
        None, exclude_if=_omit_none,
        description="Who can use this model and what is blocked; omitted when not recorded",
    )
    size: Optional[ModelSize] = Field(
        None, exclude_if=_omit_none,
        description="Total parameters, recorded for small models only; omitted when not recorded",
    )
    task_costs: Optional[List[TaskCosts]] = Field(
        None, exclude_if=_omit_none,
        description="Published cost of one attempt at a task by effort level; omitted when none is published",
    )

    @computed_field
    @property
    def input_per_1m_usd(self) -> float:
        """USD per million input tokens: cost_per_input_token times 1,000,000."""
        return usd_per_1m(self.cost_per_input_token)

    @computed_field
    @property
    def output_per_1m_usd(self) -> float:
        """USD per million output tokens: cost_per_output_token times 1,000,000."""
        return usd_per_1m(self.cost_per_output_token)


class PerformanceResponse(BaseModel):
    """Response model for performance comparison endpoint."""

    models: List[PerformanceMetrics] = Field(..., description="Performance metrics for each model")
    total_models: int = Field(..., description="Total number of models")
    best_throughput: Optional[str] = Field(None, description="Model with best measured throughput; null when none is measured")
    lowest_latency: Optional[str] = Field(None, description="Model with lowest measured latency; null when none is measured")
    largest_context: Optional[str] = Field(None, description="Model with largest context window")
    best_value: Optional[str] = Field(None, description="Model with the most context for its price; ignores quality")
    best_quality_value: Optional[str] = Field(None, description="Model with best quality/cost ratio")
    provider_status: List[ProviderStatusInfo] = Field(default_factory=list, description="Status of each provider")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC), description="Response timestamp")


class ModelUseCase(BaseModel):
    """Use case information for a specific LLM model."""

    model_config = ConfigDict(protected_namespaces=())

    model_name: str = Field(..., description="Name of the LLM model")
    provider: str = Field(..., description="Provider of the model")
    best_for: str = Field(..., description="Quick summary of what this model is best for")
    use_cases: List[str] = Field(..., description="List of ideal use cases")
    strengths: List[str] = Field(..., description="Key strengths of this model")
    context_window: Optional[int] = Field(None, description="Maximum context window size")
    cost_tier: str = Field(..., description="Cost tier: low, medium, high")
    local_cost: Optional[LocalUseCaseCost] = Field(
        None,
        exclude_if=_omit_none,
        description="Cost figures in the requested/detected currency; cost_tier itself stays USD-derived",
    )


class UseCaseResponse(BaseModel):
    """Response model for use cases endpoint."""

    models: List[ModelUseCase] = Field(..., description="Use case information for each model")
    total_models: int = Field(..., description="Total number of models")
    providers: List[str] = Field(..., description="List of providers included")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC), description="Response timestamp")
    currency_conversion: Optional[CurrencyConversion] = Field(
        None, exclude_if=_omit_none, description="Present when models[].local_cost is populated"
    )


class EndpointMetricResponse(BaseModel):
    """Metrics for a single endpoint."""

    model_config = ConfigDict(protected_namespaces=())

    endpoint: str = Field(..., description="Endpoint path and method (method path)")
    path: str = Field(..., description="Request path")
    method: str = Field(..., description="HTTP method")
    call_count: int = Field(..., description="Total number of calls to this endpoint")
    error_count: int = Field(..., description="Number of failed requests")
    success_rate: float = Field(..., description="Success rate as percentage")
    avg_response_time_ms: float = Field(..., description="Average response time in milliseconds")
    min_response_time_ms: float = Field(..., description="Minimum response time in milliseconds")
    max_response_time_ms: float = Field(..., description="Maximum response time in milliseconds")
    first_called: Optional[str] = Field(None, description="ISO timestamp of first call")
    last_called: Optional[str] = Field(None, description="ISO timestamp of last call")


class ProviderAdoptionResponse(BaseModel):
    """Adoption metrics for a provider."""

    provider_name: str = Field(..., description="Name of the provider")
    model_requests: int = Field(..., description="Total number of model requests for this provider")
    unique_models_requested: int = Field(..., description="Number of unique models requested")
    total_cost_estimated: float = Field(..., description="Total estimated cost (USD)")
    last_requested: Optional[str] = Field(None, description="ISO timestamp of last request")


class FeatureUsageResponse(BaseModel):
    """Usage metrics for a feature."""

    feature_name: str = Field(..., description="Name of the feature")
    usage_count: int = Field(..., description="Total number of times feature was used")
    last_used: Optional[str] = Field(None, description="ISO timestamp of last usage")


class ClientLocationStats(BaseModel):
    """Statistics about client locations."""

    country: str = Field(..., description="Country name")
    country_code: str = Field(..., description="ISO country code")
    request_count: int = Field(..., description="Number of requests from this country")
    unique_clients: int = Field(..., description="Number of unique IP addresses from this country")


class BrowserStats(BaseModel):
    """Statistics about browsers used by clients."""

    browser_name: str = Field(..., description="Browser name (e.g., Chrome, Firefox)")
    request_count: int = Field(..., description="Number of requests from this browser")
    unique_clients: int = Field(..., description="Number of unique clients using this browser")


class TelemetryOverallStats(BaseModel):
    """Overall telemetry statistics."""

    total_requests: int = Field(..., description="Total API requests since startup")
    total_errors: int = Field(..., description="Total failed requests")
    error_rate: float = Field(..., description="Error rate as percentage")
    total_endpoints: int = Field(..., description="Number of unique endpoints called")
    total_providers_adopted: int = Field(..., description="Number of providers adopted")
    total_features_used: int = Field(..., description="Number of distinct features used")
    avg_response_time_ms: float = Field(..., description="Average response time across all endpoints")
    unique_clients: int = Field(..., description="Number of unique client IP addresses")
    unique_countries: int = Field(..., description="Number of unique countries")
    uptime_since: str = Field(..., description="ISO timestamp when telemetry tracking started")
    timestamp: str = Field(..., description="ISO timestamp of this response")


class PricingSnapshotRecord(BaseModel):
    """A single pricing snapshot row."""

    model_config = ConfigDict(protected_namespaces=())

    model_name: str = Field(..., description="LLM model name")
    provider: str = Field(..., description="Provider name")
    cost_per_input_token: float = Field(..., description="Input token cost in USD")
    cost_per_output_token: float = Field(..., description="Output token cost in USD")
    captured_at: float = Field(..., description="Unix timestamp of the snapshot")
    subscription_monthly_usd: Optional[float] = Field(None, description="Monthly subscription cost in USD (for subscription-based tools)")


class PricingHistoryResponse(BaseModel):
    """Response for GET /pricing/history."""

    snapshots: List[PricingSnapshotRecord] = Field(..., description="Snapshot rows")
    total: int = Field(..., description="Total matching rows (before limit)")


class PricingTrendRecord(BaseModel):
    """Price trend for a single model over a time period."""

    model_config = ConfigDict(protected_namespaces=())

    model_name: str = Field(..., description="LLM model name")
    provider: str = Field(..., description="Provider name")
    input_change_pct: float = Field(..., description="Input price change percentage")
    output_change_pct: float = Field(..., description="Output price change percentage")
    direction: str = Field(..., description="'increased', 'decreased', or 'unchanged'")
    first_seen: float = Field(..., description="Unix timestamp of first snapshot in range")
    last_seen: float = Field(..., description="Unix timestamp of most recent snapshot")
    first_input: float = Field(..., description="Input price at first snapshot")
    last_input: float = Field(..., description="Input price at most recent snapshot")
    first_output: float = Field(..., description="Output price at first snapshot")
    last_output: float = Field(..., description="Output price at most recent snapshot")


class PricingTrendsResponse(BaseModel):
    """Response for GET /pricing/trends."""

    trends: List[PricingTrendRecord] = Field(..., description="Models with largest price changes")
    days: int = Field(..., description="Look-back window in days")


class SubscriptionTrendRecord(BaseModel):
    """Price trend for a single subscription-based tool over a time period."""

    model_config = ConfigDict(protected_namespaces=())

    model_name: str
    provider: str
    subscription_change_pct: float
    direction: str  # 'increased', 'decreased', 'unchanged'
    first_seen: float
    last_seen: float
    first_price: float
    last_price: float


class SubscriptionTrendsResponse(BaseModel):
    """Response for GET /pricing/subscription-trends."""

    trends: List[SubscriptionTrendRecord]
    days: int


class PricingAlertRequest(BaseModel):
    """Request body for POST /pricing/alerts."""

    model_config = ConfigDict(json_schema_extra={"examples": [
        {"url": "https://example.com/price-alert", "threshold_pct": 5, "model_name": "claude-haiku-5-5"}
    ]})

    url: str = Field(
        ...,
        description=(
            "Public https webhook URL to POST when the alert fires "
            "(no private, internal or loopback hosts; redirects are not followed)"
        ),
    )
    threshold_pct: float = Field(
        5.0, gt=0, description="Minimum absolute % price change that triggers the alert"
    )
    provider: Optional[str] = Field(None, description="Limit to a specific provider (None = all)")
    model_name: Optional[str] = Field(
        None, description="Limit to a specific model name (None = all)"
    )


class PricingAlertRecord(BaseModel):
    """A stored price-change alert."""

    model_config = ConfigDict(protected_namespaces=())

    id: int = Field(..., description="Unique alert ID")
    url: str = Field(..., description="Webhook URL")
    threshold_pct: float = Field(..., description="Trigger threshold in percentage")
    provider: Optional[str] = Field(None, description="Provider filter (None = all)")
    model_name: Optional[str] = Field(None, description="Model filter (None = all)")
    created_at: float = Field(..., description="Unix timestamp when the alert was registered")


class PricingAlertRegistration(PricingAlertRecord):
    """Response for POST /pricing/alerts (v1.81.0): the record plus its one-time alert_token."""

    alert_token: str = Field(
        ...,
        description=(
            "Secret credential for viewing or deleting this one alert. Shown only once; "
            "stored only as a hash, so it cannot be recovered later, not even by the operator."
        ),
    )
    alert_token_notice: str = Field(..., description="Once-only save instructions for alert_token")


class PricingAlertTokenRequest(BaseModel):
    """Request body for POST /pricing/alerts/self/view and /self/delete (v1.81.0).

    No length or pattern constraint on purpose: every string (or a missing field)
    reaches the same 404 invalid_alert_token refusal. No alert id is accepted.
    """

    alert_token: Optional[str] = Field(
        None, description="the alert_token returned once at registration"
    )


class PricingAlertSelfDeleteResponse(BaseModel):
    """Response for POST /pricing/alerts/self/delete (v1.81.0)."""

    deleted: bool = Field(True, description="Always true on success")
    id: int = Field(..., description="ID of the alert that was deleted")


class PricingAlertListResponse(BaseModel):
    """Response for GET /pricing/alerts."""

    alerts: List[PricingAlertRecord] = Field(..., description="All registered alerts")
    total: int = Field(..., description="Number of registered alerts")


class BudgetAlertRequest(BaseModel):
    """Request body for POST /usage/alerts."""

    url: str = Field(
        ...,
        description=(
            "Public https webhook URL to POST when spend crosses threshold_usd "
            "(no private, internal or loopback hosts; redirects are not followed)"
        ),
    )
    threshold_usd: float = Field(..., gt=0, description="Spend level in USD that triggers the alert")
    org_id: Optional[str] = Field(
        None, description="Organisation to monitor (None = total spend across all orgs)"
    )
    period_days: int = Field(
        30, ge=1, le=365, description="Rolling look-back window for the spend check, in days"
    )
    hard_stop: bool = Field(
        False,
        description=(
            "v1.77.0: when true and org_id is set, the dispatch gateway refuses new dispatches "
            "for that org (402 budget_hard_stop) once recorded spend over period_days has reached "
            "threshold_usd. Org-less alerts are notify-only even with this flag."
        ),
    )


class BudgetAlertRecord(BaseModel):
    """A stored budget alert."""

    id: int = Field(..., description="Unique alert ID")
    url: str = Field(..., description="Webhook URL")
    org_id: Optional[str] = Field(None, description="Organisation filter (None = all orgs)")
    threshold_usd: float = Field(..., description="Spend threshold in USD")
    period_days: int = Field(..., description="Rolling look-back window in days")
    created_at: float = Field(..., description="Unix timestamp when the alert was registered")
    last_fired_at: Optional[float] = Field(None, description="Unix timestamp this alert last fired, if ever")
    hard_stop: bool = Field(False, description="Whether this alert also blocks dispatch for its org once reached")


class BudgetAlertListResponse(BaseModel):
    """Response for GET /usage/alerts."""

    alerts: List[BudgetAlertRecord] = Field(..., description="All registered budget alerts")
    total: int = Field(..., description="Number of registered budget alerts")


class PickChoice(BaseModel):
    """The model to start with (v1.120.0)."""

    model: str
    provider: str
    effort: Optional[str] = Field(None, exclude_if=_omit_none, description="Coding only: the effort level the test measured")
    input: Optional[float] = Field(None, exclude_if=_omit_none, description="USD per 1M input tokens")
    output: Optional[float] = Field(None, exclude_if=_omit_none, description="USD per 1M output tokens")
    billions: Optional[float] = Field(None, exclude_if=_omit_none, description="Billions of parameters, small models only")
    cost: float = Field(..., description="In the unit that cost_unit names")
    cost_unit: str = Field(..., description="'USD for one attempt' for coding, else USD per 1M tokens")
    score: float = Field(..., description="Out of 100: the test score for coding, else the general quality score")
    reason: str = Field(..., description="The rule that chose it")


class PickRequest(BaseModel):
    """Request body for POST /pick. Nothing here is stored."""

    model_config = ConfigDict(json_schema_extra={"examples": [{"task": "write a sales email"}]})

    task: str = Field("", max_length=10_000, description="What you want to do, in plain words, e.g. 'fix a python bug'")
    max_cost: Optional[float] = Field(
        None, ge=0, description="Coding: most to pay for one attempt, in USD. Other work: highest average USD per 1M tokens")
    min_score: Optional[float] = Field(
        None, ge=0, description="Lowest score to accept. Coding: test score. Other work: general quality score")
    client: Optional[str] = Field(
        None, max_length=100, description="Only compare models that this coding tool can run, e.g. 'claude_code' or 'cursor'")


class PickResponse(BaseModel):
    """Which model and effort level to start with, the same answer as the npm pick command (v1.120.0)."""

    asked: Optional[str] = Field(None, description="The words as they were read")
    read_as: str = Field(..., description="'coding', 'general', 'small', '3d', 'media' or 'unclear'")
    because: List[str] = Field(default_factory=list, description="The words that decided it")
    answer: str = Field(..., description="The answer in a few plain sentences")
    pick: Optional[PickChoice] = Field(None, description="The model to start with, or null when nothing can be picked")
    strongest: Optional[Dict[str, Any]] = Field(
        None, description="The highest score, given beside the pick when nothing says how demanding the work is")
    results: List[Dict[str, Any]] = Field(
        default_factory=list, description="Every step where paying more helps, with the source. One entry per test")
    text: str = Field(..., description="The full answer as the npm command prints it")


class RouterRequest(BaseModel):
    """Request body for POST /router/recommend."""

    model_config = ConfigDict(json_schema_extra={"examples": [{"description": "fix a python bug"}]})

    description: Optional[str] = Field(
        None, max_length=10_000,
        description=(
            "What you want to do, in plain words, e.g. 'fix a python bug' or 'write a sales email' (v1.120.0). "
            "The pick is then the same as from GET /pick and the npm pick command"
        ),
    )
    max_cost_per_1m_tokens: Optional[float] = Field(
        None, description="Maximum acceptable average cost per 1M tokens (USD)"
    )
    min_quality_score: Optional[float] = Field(
        None, ge=0, le=100, description="Minimum quality score (0-100, half the Epoch Capabilities Index; GPT-5 is 75)"
    )
    min_context_window: Optional[int] = Field(
        None, ge=0, description="Minimum required context window size (tokens)"
    )
    preferred_provider: Optional[str] = Field(
        None, description="Preferred provider name (10% score boost applied)"
    )
    task_type: Optional[str] = Field(
        None,
        description=(
            "Task type hint: 'code' | 'chat' | 'analysis' | 'summarization' | "
            "'code_completion' | 'code_chat' | 'code_refactor' | 'agentic_coding'"
        ),
    )
    prefer_low_latency: bool = Field(
        False,
        description=(
            "Prioritise models with a lower measured latency. Estimated speeds are ignored, "
            "so this changes nothing until measured speeds exist"
        ),
    )
    exclude_reasoning_models: bool = Field(
        False,
        description="Exclude slow thinking/reasoning models (e.g. o1, o3, R1, claude-3-7-sonnet)",
    )
    include_restricted: bool = Field(
        False,
        description=(
            "Also consider models that only organizations approved by the maker can use, "
            "such as Claude Mythos. Set it when your organization has that approval"
        ),
    )
    client: Optional[str] = Field(
        None,
        max_length=100,
        description=(
            "AI coding client / tool the caller runs, e.g. 'Claude Code', 'cursor', "
            "'github copilot', 'cline'. A recognised client RESTRICTS the candidates to "
            "models it can run before ranking (restrict-then-rank); an unrecognised name "
            "returns the unfiltered result plus a client_note. Case- and "
            "separator-insensitive. Recognised: claude_code, claude_desktop, cursor, "
            "github_copilot, windsurf, cline, continue, zed, jetbrains_ai, gemini_cli, "
            "codex_cli, aider, amazon_q, chatgpt_desktop."
        ),
    )
    ide_context: Optional[str] = Field(
        None,
        max_length=100,
        description=(
            "Deprecated alias of client; same values ('copilot' | 'cursor' | 'windsurf' | "
            "'claude_code' | 'jetbrains' | 'amazon_q'), same restrict-then-rank meaning."
        ),
    )
    monthly_budget_usd: Optional[float] = Field(
        None,
        description=(
            "Monthly spend ceiling in USD. Combined with estimated_monthly_requests, "
            "avg_input_tokens, and avg_output_tokens to compute projected monthly cost "
            "and hard-filter models that exceed it. For subscription tools, filters by "
            "subscription_monthly_usd <= monthly_budget_usd."
        ),
    )
    estimated_monthly_requests: int = Field(
        1000,
        ge=1,
        description="Estimated number of API requests per month (used with monthly_budget_usd)",
    )
    avg_input_tokens: int = Field(
        500,
        ge=1,
        description="Average input tokens per request (used with monthly_budget_usd)",
    )
    avg_output_tokens: int = Field(
        200,
        ge=1,
        description="Average output tokens per request (used with monthly_budget_usd)",
    )


class RouterResponse(BaseModel):
    """Response body for POST /router/recommend."""

    recommended: PricingMetrics = Field(..., description="Best matching model")
    score: float = Field(..., description=(
        "Quality per dollar of the recommended model, with your preferences applied. Models are not ordered by it"
    ))
    reason: str = Field(..., description="Human-readable explanation of the recommendation")
    alternatives: List[PricingMetrics] = Field(
        default_factory=list, description="Up to 3 alternative models"
    )
    answer: Optional[str] = Field(
        None, exclude_if=_omit_none,
        description="The answer in a few plain sentences, the same as from GET /pick (v1.120.0)",
    )
    pick: Optional[PickChoice] = Field(
        None, exclude_if=_omit_none,
        description="The model to start with, its cost and, for coding, its effort level. Absent when nothing can be picked",
    )
    routing_id: str = Field(..., description="Unique routing decision ID (UUID4) for feedback")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))
    cached: bool = Field(
        False,
        description=(
            "True if this recommendation was served from the ~5 minute "
            "in-memory recommendation cache rather than freshly computed"
        ),
    )
    currency_conversion: Optional[CurrencyConversion] = Field(
        None,
        exclude_if=_omit_none,
        description="Present when recommended.local_prices / alternatives[].local_prices are populated",
    )
    applied_client: Optional[str] = Field(
        None,
        exclude_if=_omit_none,
        description="Canonical id of the recognised client the candidate set was restricted to",
    )
    client_source: Optional[str] = Field(
        None,
        exclude_if=_omit_none,
        description="'explicit' when a client was passed (REST never infers one)",
    )
    client_as_of: Optional[str] = Field(
        None, exclude_if=_omit_none, description="Date the client table entry was last verified"
    )
    client_note: Optional[str] = Field(
        None,
        exclude_if=_omit_none,
        description="Plain-language note: what was restricted, or that the client was unrecognised",
    )


class RouterFeedbackRequest(BaseModel):
    """Request body for POST /router/feedback."""

    routing_id: str = Field(..., description="routing_id from a prior /router/recommend response")
    was_used: bool = Field(..., description="Whether the recommended model was actually used")
    actual_model_used: Optional[str] = Field(
        None, description="Model actually used if different from recommendation"
    )
    notes: Optional[str] = Field(None, description="Free-text notes about the routing decision")


class RouterFeedbackResponse(BaseModel):
    """Response body for POST /router/feedback."""

    routing_id: str = Field(..., description="The routing ID feedback was recorded for")
    recorded: bool = Field(..., description="Whether feedback was recorded successfully")


class SavingsRecord(BaseModel):
    """A single routing savings record."""

    model_config = ConfigDict(protected_namespaces=())

    id: int = Field(..., description="Unique record ID")
    org_id: Optional[str] = Field(None, description="Organisation identifier")
    api_key_tier: Optional[str] = Field(None, description="API key tier")
    requested_at: float = Field(..., description="Unix timestamp of the routing request")
    recommended_model: str = Field(..., description="Recommended model name")
    recommended_provider: str = Field(..., description="Recommended model provider")
    recommended_cost_per_1m: float = Field(..., description="Recommended model cost per 1M tokens")
    baseline_model: Optional[str] = Field(
        None, description="The next choice after the recommended model (before v1.121.0, the most expensive one)"
    )
    baseline_cost_per_1m: Optional[float] = Field(None, description="Baseline model cost per 1M tokens")
    savings_per_1m: Optional[float] = Field(None, description="Cost savings per 1M tokens vs baseline")
    task_type: Optional[str] = Field(None, description="Task type hint provided by caller")
    ide_context: Optional[str] = Field(None, description="IDE context hint used in the routing request")


class SavingsResponse(BaseModel):
    """Response for GET /telemetry/savings."""

    records: List[SavingsRecord] = Field(..., description="Routing savings records")
    total: int = Field(..., description="Total matching records")
    total_savings_per_1m: float = Field(
        ..., description="Sum of savings_per_1m across records. Not money saved: see avg_savings_per_1m"
    )
    avg_savings_per_1m: Optional[float] = Field(
        None, description="Average saving per 1M tokens over the picks that had another choice"
    )
    org_id: Optional[str] = Field(None, description="Organisation filter applied")
    days: int = Field(..., description="Look-back window in days")
    acceptance_rate: Optional[float] = Field(
        None, description="Fraction of routing decisions where the recommendation was used (0-1)"
    )


class IDEBreakdownRecord(BaseModel):
    """Routing analytics broken down by IDE context."""
    ide_context: Optional[str] = Field(None, description="IDE context value (None = no context provided)")
    total_decisions: int = Field(..., description="Total routing decisions with this ide_context")
    total_savings_per_1m: float = Field(..., description="Sum of savings_per_1m for this ide_context")
    acceptance_rate: Optional[float] = Field(None, description="Fraction of decisions where recommendation was used")


class IDEBreakdownResponse(BaseModel):
    """Response for GET /telemetry/ide-savings."""
    breakdown: List[IDEBreakdownRecord] = Field(..., description="Per-IDE-context analytics")
    days: int = Field(..., description="Look-back window in days")
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ConversationSummary(BaseModel):
    """Metadata summary for a single stored conversation."""

    id: str = Field(..., description="Unique conversation ID (UUID)")
    updated_at: float = Field(..., description="Unix timestamp of the last update (0.0 for in-memory)")
    turn_count: int = Field(..., description="Total number of messages (user + assistant turns)")
    preview: Optional[str] = Field(None, description="First 120 chars of the most recent user message")


class ConversationListResponse(BaseModel):
    """Response for GET /agent/conversations."""

    conversations: List[ConversationSummary] = Field(..., description="Stored conversations, newest first")
    total: int = Field(..., description="Total number of stored conversations")


class StoredChatsRequest(BaseModel):
    """Request body for POST /admin/chats/rewrite (v1.100.0)."""

    confirm: Optional[str] = Field(None, max_length=20, description="Must be `REWRITE`; anything else changes nothing")


class StoredChatsResponse(BaseModel):
    """Counts for GET and POST /admin/chats/rewrite (v1.100.0). No ids and no chat text."""

    applied: bool = Field(..., description="False for the count, True after a rewrite")
    chats: int = Field(..., description="Stored pricing chats looked at")
    messages: int = Field(..., description="Messages in them")
    chats_to_change: int = Field(..., description="Chats with at least one message the rule changes")
    messages_to_change: int = Field(..., description="Messages the rule changes")
    chats_changed: int = Field(..., description="Chats rewritten (0 for the count)")
    messages_changed: int = Field(..., description="Messages rewritten (0 for the count)")
    unreadable: int = Field(..., description="Rows that are not valid chat data, left as they are")


class TelemetryResponse(BaseModel):
    """Complete telemetry data response."""

    overall_stats: TelemetryOverallStats = Field(..., description="Overall statistics")
    endpoints: List[EndpointMetricResponse] = Field(..., description="Per-endpoint metrics")
    provider_adoption: List[ProviderAdoptionResponse] = Field(..., description="Provider adoption metrics")
    features: List[FeatureUsageResponse] = Field(..., description="Feature usage metrics")
    client_locations: List[ClientLocationStats] = Field(
        default_factory=list,
        description="Geographic distribution of requests"
    )
    top_browsers: List[BrowserStats] = Field(
        default_factory=list,
        description="Top browsers used by clients"
    )
    timestamp: datetime = Field(default_factory=lambda: datetime.now(UTC), description="Response timestamp")


class UsageEventRequest(BaseModel):
    """Request model for reporting a single actual LLM usage event."""

    model_config = ConfigDict(json_schema_extra={"examples": [
        {"model_name": "claude-haiku-5-5", "input_tokens": 1200, "output_tokens": 300}
    ]})

    model_name: str = Field(..., description="Name of the LLM model that was called")
    input_tokens: int = Field(..., ge=0, description="Number of input tokens actually used")
    output_tokens: int = Field(..., ge=0, description="Number of output tokens actually used")
    occurred_at: Optional[float] = Field(
        None, description="Unix timestamp when the call happened; defaults to ingestion time"
    )
    request_id: Optional[str] = Field(
        None, description="Idempotency key — resubmitting the same request_id for the same org is a no-op"
    )
    session_id: Optional[str] = Field(
        None,
        description=(
            "Optional session ID to tag this event with, so it can later be grouped and "
            "retrieved via GET /usage/session/{session_id} — e.g. a bounded burst of calls "
            "like a coding-agent run or a chat session"
        ),
    )
    cached_input_tokens: int = Field(
        0, ge=0, description="How many of input_tokens were reused (cached) input, charged at the lower price"
    )
    effort: Optional[Literal["low", "medium", "high", "xhigh", "max"]] = Field(
        None, description="Effort level the call ran at"
    )
    task_finished: Optional[bool] = Field(
        None,
        description=(
            "Whether the task this session_id stands for is finished. Send it on the task's last call; "
            "the last value sent wins. To mark a task later, send an event with zero tokens"
        ),
    )

    @model_validator(mode="after")
    def _marks_fit(self) -> "UsageEventRequest":
        if self.cached_input_tokens > self.input_tokens:
            raise ValueError("cached_input_tokens is part of input_tokens, so it can't be larger")
        if self.task_finished is not None and not self.session_id:
            raise ValueError("task_finished needs a session_id, which says which calls belong to the task")
        return self


class UsageEventResponse(BaseModel):
    """Response for POST /usage."""

    recorded: bool = Field(..., description="Whether a new row was recorded")
    duplicate: bool = Field(..., description="True if this request_id was already recorded for this org")
    model_name: str = Field(..., description="Resolved model name")
    provider: str = Field(..., description="Resolved provider")
    input_tokens: int = Field(..., description="Input tokens as submitted")
    output_tokens: int = Field(..., description="Output tokens as submitted")
    cost_usd: float = Field(..., description="Cost computed server-side from current pricing, in USD")
    org_id: Optional[str] = Field(None, description="Organisation this event was attributed to")
    session_id: Optional[str] = Field(None, description="Session this event was tagged with, if any")
    effort: Optional[str] = Field(None, description="Effort level as submitted")
    task_finished: Optional[bool] = Field(None, description="Whether the task finished, as submitted")


class UsageBatchRequest(BaseModel):
    """Request model for reporting multiple usage events at once."""

    events: List[UsageEventRequest] = Field(..., min_length=1, max_length=500, description="Usage events to record")


class UsageBatchResponse(BaseModel):
    """Response for POST /usage/batch."""

    recorded: int = Field(..., description="Number of new events recorded")
    duplicates: int = Field(..., description="Number of events skipped as duplicates")
    failed: int = Field(..., description="Number of events that failed (e.g. unknown model)")
    errors: List[str] = Field(default_factory=list, description="Error messages for failed events")
    total_cost_usd: float = Field(..., description="Sum of cost_usd across newly recorded events")


class UsageModelBreakdown(BaseModel):
    """Spend breakdown for a single model within a usage summary."""

    model_name: str = Field(..., description="Model name")
    provider: str = Field(..., description="Provider")
    request_count: int = Field(..., description="Number of usage events recorded for this model")
    total_cost_usd: float = Field(..., description="Total cost in USD for this model")


class UsageProviderBreakdown(BaseModel):
    """Spend breakdown for a single provider within a usage summary."""

    provider: str = Field(..., description="Provider")
    request_count: int = Field(..., description="Number of usage events recorded for this provider")
    total_cost_usd: float = Field(..., description="Total cost in USD for this provider")


class OwnTaskCost(BaseModel):
    """What your own marked tasks cost with one set of models at one effort level."""

    models: List[str] = Field(..., description="Every model the tasks used")
    effort: Optional[str] = Field(None, description="Effort level; 'mixed' for several, null when not recorded")
    finished_tasks: int = Field(..., description="Tasks marked as finished")
    unfinished_tasks: int = Field(..., description="Tasks marked as not finished")
    total_cost_usd: float = Field(..., description="Spend on all these tasks, finished or not")
    cost_per_finished_task_usd: Optional[float] = Field(
        None, description="total_cost_usd divided by finished_tasks; null when none finished"
    )
    has_estimated_usage: bool = Field(False, description="True if any call's tokens were estimated from text")


class OwnTaskSpend(BaseModel):
    """Cost per finished task from recorded usage (v1.99.0). One task is one session_id."""

    finished: int = Field(0, description="Tasks marked as finished")
    unfinished: int = Field(0, description="Tasks marked as not finished")
    not_marked: int = Field(0, description="Sessions nobody marked; they are left out of the costs")
    by_model: List[OwnTaskCost] = Field(default_factory=list, description="Cheapest finished task first")


class UsageSummaryResponse(BaseModel):
    """Response for GET /usage/summary."""

    org_id: Optional[str] = Field(None, description="Organisation filter applied")
    days: int = Field(..., description="Look-back window in days")
    total_requests: int = Field(..., description="Total usage events in the window")
    total_cost_usd: float = Field(..., description="Total actual spend in USD across all recorded events")
    total_input_tokens: int = Field(..., description="Total input tokens across all recorded events")
    total_output_tokens: int = Field(..., description="Total output tokens across all recorded events")
    by_model: List[UsageModelBreakdown] = Field(default_factory=list, description="Spend broken down by model")
    by_provider: List[UsageProviderBreakdown] = Field(
        default_factory=list, description="Spend broken down by provider"
    )
    estimated_request_count: int = Field(
        0, description="Number of usage events in this window whose tokens were text-derived estimates"
    )
    has_estimated_usage: bool = Field(
        False, description="True if any usage event in this window was recorded from an estimate, not exact counts"
    )
    tasks: OwnTaskSpend = Field(
        default_factory=OwnTaskSpend, description="Cost per finished task, by models and effort level"
    )


class SessionModelBreakdown(BaseModel):
    """Actual usage breakdown for a single model within one session."""

    model_name: str = Field(..., description="Model name")
    provider: str = Field(..., description="Provider")
    request_count: int = Field(..., description="Number of usage events recorded for this model in the session")
    input_tokens: int = Field(..., description="Input tokens for this model in the session")
    output_tokens: int = Field(..., description="Output tokens for this model in the session")
    cost_usd: float = Field(..., description="Actual cost in USD for this model in the session")
    estimated_request_count: int = Field(
        0, description="Of this model's request_count, how many were recorded from text-derived estimates"
    )


class SessionRecommendationCaveat(BaseModel):
    """A caveat attached to a SessionRecommendation, e.g. a quality/cost tradeoff warning."""

    type: str = Field(..., description="Caveat type, e.g. 'quality_tradeoff'")
    message: str = Field(..., description="Plain-language description of the tradeoff")
    quality_score: float = Field(..., description="The recommended model's quality_score")
    quality_threshold: float = Field(..., description="The quality_score threshold that triggered this caveat")


class SessionRecommendation(BaseModel):
    """A model recommendation grounded in one session's actual observed usage."""

    is_optimal: bool = Field(
        ..., description="True if the session already used exactly the model the router would recommend"
    )
    recommended_model: str = Field(..., description="Recommended model name")
    recommended_provider: str = Field(..., description="Recommended model's provider")
    recommended_cost_per_1m_tokens: float = Field(
        ..., description="Recommended model's blended $/1M tokens rate (equal input/output weight)"
    )
    session_actual_cost_per_1m_tokens: float = Field(
        ..., description="This session's actual blended $/1M tokens, from its real token mix and cost"
    )
    estimated_cost_if_recommended_usd: float = Field(
        ..., description="What this session's actual token volumes would have cost on the recommended model"
    )
    savings_usd: float = Field(
        ...,
        description=(
            "total_cost_usd minus estimated_cost_if_recommended_usd. Positive means the "
            "recommended model would have been cheaper; negative means more expensive; 0 "
            "when is_optimal is true."
        ),
    )
    rationale: str = Field(
        ..., description="Plain-language reasoning grounded in this session's request count, tokens, and cost"
    )
    caveats: Optional[List[SessionRecommendationCaveat]] = Field(
        None,
        description=(
            "Present only when a caveat applies, e.g. a quality_tradeoff warning when the "
            "recommended model's quality_score is below the shared quality-tradeoff threshold. "
            "Never present when is_optimal is true."
        ),
    )


class SessionUsageAnalysisResponse(BaseModel):
    """Response for GET /usage/session/{session_id}."""

    success: bool = Field(..., description="False if no usage was recorded for this session_id")
    has_data: bool = Field(..., description="False when session_id has zero recorded usage events")
    session_id: str = Field(..., description="The session_id analyzed")
    error: Optional[str] = Field(None, description="Present when has_data is false")
    total_requests: Optional[int] = Field(None, description="Total usage events recorded for this session")
    total_input_tokens: Optional[int] = Field(None, description="Total input tokens for this session")
    total_output_tokens: Optional[int] = Field(None, description="Total output tokens for this session")
    total_cost_usd: Optional[float] = Field(None, description="Total actual cost in USD for this session")
    by_model: List[SessionModelBreakdown] = Field(
        default_factory=list, description="Per-model breakdown; more than one entry if the session mixed models"
    )
    first_occurred_at: Optional[float] = Field(None, description="Unix timestamp of the earliest event")
    last_occurred_at: Optional[float] = Field(None, description="Unix timestamp of the latest event")
    estimated_request_count: Optional[int] = Field(
        None, description="Of total_requests, how many were recorded from text-derived estimates (e.g. via import_session_usage)"
    )
    has_estimated_usage: Optional[bool] = Field(
        None, description="True if any of this session's usage was recorded from an estimate, not exact counts"
    )
    recommendation: Optional[SessionRecommendation] = Field(
        None, description="Absent when has_data is false or no model could be matched"
    )
