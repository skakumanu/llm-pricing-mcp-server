"""Configuration settings for the MCP server."""
from pydantic import SecretStr
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource
from typing import Optional
from src import __version__


# Env keys of settings that have been removed. A deployment's .env may still carry
# them, so they are dropped before validation and startup is unaffected. Any other
# unknown .env key (a typo such as MCP_APIKEY) still fails loudly under extra="forbid".
RETIRED_ENV_KEYS = frozenset({
    "anyscale_api_key",  # v1.81.2: provider retired
    "benchmark_cache_ttl_hours",  # v1.96.0: quality scores are no longer fetched at run time
    "geo_lookup_timeout_seconds",  # v1.99.6: an address's country comes from a table on the server
})


class _WithoutRetiredKeys(PydanticBaseSettingsSource):
    """Wraps the .env source and drops RETIRED_ENV_KEYS (case-insensitive)."""

    def __init__(self, settings_cls, inner: PydanticBaseSettingsSource):
        super().__init__(settings_cls)
        self._inner = inner

    def get_field_value(self, field, field_name):  # unused: __call__ is overridden
        return None, field_name, False

    def __call__(self):
        return {k: v for k, v in self._inner().items() if k.lower() not in RETIRED_ENV_KEYS}


class Settings(BaseSettings):
    """Application settings."""

    # API Keys (All Optional - System works without them)
    openai_api_key: Optional[str] = None
    anthropic_api_key: Optional[str] = None
    google_api_key: Optional[str] = None
    cohere_api_key: Optional[str] = None
    mistral_api_key: Optional[str] = None
    groq_api_key: Optional[str] = None
    together_api_key: Optional[str] = None
    fireworks_api_key: Optional[str] = None
    perplexity_api_key: Optional[str] = None
    ai21_api_key: Optional[str] = None
    xai_api_key: Optional[str] = None
    deepseek_api_key: Optional[str] = None
    cerebras_api_key: Optional[str] = None
    nvidia_api_key: Optional[str] = None
    replicate_api_key: Optional[str] = None
    salesforce_api_key: Optional[str] = None
    promptql_api_key: Optional[str] = None
    snowflake_api_key: Optional[str] = None
    oracle_api_key: Optional[str] = None
    deepinfra_api_key: Optional[str] = None
    novita_api_key: Optional[str] = None
    vercel_ai_gateway_api_key: Optional[str] = None
    nebius_api_key: Optional[str] = None

    # API Authentication
    mcp_api_key: Optional[str] = None
    mcp_api_key_header: str = "x-api-key"

    # Request limits
    max_body_bytes: int = 1_000_000
    rate_limit_per_minute: int = 60
    rate_limit_free: int = 30
    rate_limit_pro: int = 120
    rate_limit_enterprise: int = 600
    # File in which several worker processes keep one request count (src/services/rate_limiter.py).
    # Use a memory-backed path. entrypoint.sh sets it; unset, each process counts for itself.
    rate_limit_shared_path: Optional[str] = None

    # Server Configuration
    server_host: str = "0.0.0.0"  # nosec B104
    server_port: int = 8000
    debug: bool = False

    # Application metadata
    app_name: str = "LLM Pricing MCP Server"
    app_version: str = __version__
    app_description: str = (
        "Dynamic pricing comparison server for LLM models across 17 major providers"
        " with geolocation and health checks"
    )

    # Conversation persistence (None = in-memory only; path = SQLite file)
    conversation_db_path: Optional[str] = None   # e.g. "conversations.db"
    # v1.87.0 — env CONVERSATION_RETENTION_DAYS. Conversations not updated within this many days
    # are purged (at startup and after saves); <= 0 disables. The privacy policy quotes it.
    conversation_retention_days: int = 90

    # Webhook signing secret (None = unsigned; set to a long random string in production)
    webhook_secret: Optional[str] = None

    # v1.80.1 — env WEBHOOK_ALLOW_PRIVATE_TARGETS. LOCAL DEVELOPMENT ONLY, never set on Fly.
    # When on, webhook alerts may target http:// and private/loopback/internal hosts
    # (src/services/webhook_guard.py); a WARNING is logged at startup. No request can change it.
    webhook_allow_private_targets: bool = False

    # Stripe / Billing
    stripe_secret_key: Optional[str] = None
    stripe_webhook_secret: Optional[str] = None
    stripe_price_id_pro: Optional[str] = None
    stripe_price_id_enterprise: Optional[str] = None
    billing_db_path: str = "billing.db"
    billing_base_url: str = "http://localhost:8000"
    # v1.84.0: a paid customer whose renewal failed keeps the stored tier for this many
    # days (billing_status = past_due); after that the *effective* tier is free until
    # Stripe reports the invoice paid. Stored tiers change only through Stripe events.
    billing_past_due_grace_days: int = 14
    # v1.86.0: the full-refund window the refund policy (/refunds, FAQ) quotes. Policy copy
    # only: refunds are never automatic; the owner reviews every request.
    billing_refund_window_days: int = 14
    # v1.86.0: operator flag marking the legal pages (/terms, /privacy, ...) in force. Default
    # off. Even when on, services/legal_pages.py treats the pages as draft (and keeps checkout
    # disabled) while any [PLACEHOLDER] remains in docs/legal/*.md.
    legal_pages_live: bool = False

    # Support agent (v1.84.0). A second ReAct agent (agent/support_agent.py) that answers
    # account, billing, key and FAQ questions on the operator's LLM key. Per-caller daily
    # USD caps by tier (anonymous strictest); the authoritative ceiling is the
    # orchestrator spend ledger (workflow support_triage, global monthly cap). A cap hit
    # returns a deterministic non-LLM fallback (FAQ links + escalation), never a 5xx.
    support_enabled: bool = True
    support_daily_cap_anonymous_usd: float = 0.10
    support_daily_cap_free_usd: float = 0.50
    support_daily_cap_pro_usd: float = 3.00
    support_daily_cap_enterprise_usd: float = 10.00
    support_max_escalations_per_day: int = 3        # identified customers; anonymous callers get 1
    # Used to price a support turn only when AGENT_MODEL is not in the pricing catalogue.
    support_fallback_price_per_1m_in_usd: float = 3.0
    support_fallback_price_per_1m_out_usd: float = 15.0

    # Pricing history
    pricing_history_db_path: str = "pricing_history.db"
    pricing_snapshot_interval_hours: int = 6     # how often to snapshot live prices

    # Agent / RAG
    agent_llm_provider: str = "anthropic"        # "anthropic" | "openai"
    agent_model: str = "claude-sonnet-4-6"       # model name for the chosen provider
    agent_max_history_turns: int = 10            # max conversation turns to keep
    agent_max_iterations: int = 5               # max ReAct loop iterations
    # v1.105.0: the most the pricing chat may cost in a UTC day on the operator's LLM key, for one
    # caller and for everybody together (src/services/chat_budget.py). 0 stops the chat.
    agent_daily_cap_per_caller_usd: float = 0.25
    agent_daily_cap_usd: float = 2.00
    rag_top_k: int = 5                          # number of chunks to retrieve
    rag_docs_path: str = "docs"                 # path to markdown docs folder
    rag_use_embeddings: bool = False            # True = use OpenAI embeddings; False = TF-IDF

    # Local currency (v1.76.0). Detection is best-effort and only ever reads the
    # request's IP transiently; the rate and country tables are vendored (nothing is fetched per request).
    currency_detection_enabled: bool = True     # False = never infer a country from the IP
    ip_countries_path: Optional[str] = None     # override for data/ip_countries.bin.xz
    exchange_rates_path: Optional[str] = None   # override for data/exchange_rates.json
    quality_scores_path: Optional[str] = None   # override for data/quality_scores.json
    speed_measurements_path: Optional[str] = None   # override for data/speed_measurements.json
    task_costs_path: Optional[str] = None   # override for data/task_costs.json
    price_pages_path: Optional[str] = None   # override for data/price_pages.json
    price_rules_path: Optional[str] = None   # override for data/price_rules.json
    # v1.84.1: on Fly the volume mount at /app/data shadows the image's data/ directory, so
    # the vendored registry snapshot and the registry-sourced model files are read from the
    # copy the Dockerfile places under /app/vendored (paths set in fly.toml). Unset = repo paths.
    price_snapshot_path: Optional[str] = None   # override for data/model_prices_snapshot.json
    registry_models_dir: Optional[str] = None   # override for data/registry_models/

    # Dispatch gateway (v1.77.0). Provider keys are never read from here — callers
    # bring their own per request (X-Provider-Key-<Provider> headers) or store them
    # per org (v1.79.0, /dispatch/keys); these only shape the failover loop and the
    # receipt store.
    dispatch_enabled: bool = True                # False = POST /v1/chat/completions dispatch mode -> 503
    dispatch_default_max_tokens: int = 1024      # when the caller omits max_tokens (Anthropic requires one)
    dispatch_attempt_timeout_ms: int = 30_000    # per-attempt provider timeout
    dispatch_max_attempts: int = 3               # failover attempts (1 when failover is off or pinned)
    dispatch_receipt_retention_days: int = 90    # metadata-only receipt rows purged past this age

    # Stored per-org provider keys (v1.79.0). Server secret the customers' stored provider
    # keys are encrypted under (AES-256-GCM via HKDF): base64url of >= 32 random bytes, env
    # PROVIDER_KEY_ENCRYPTION_KEY. Unset/invalid = /dispatch/keys answers 503 and dispatch is
    # header-only. Changing it makes every stored key need re-registration. SecretStr so a
    # repr of Settings never shows it.
    provider_key_encryption_key: Optional[SecretStr] = None

    # Orchestrator core (v1.83.0). One logical orchestrator (run ids, run log, approval
    # queue, budget ledger, settings) in its own SQLite file on the volume. The intake key
    # is a SEPARATE credential for the GitHub Actions executor; it is accepted only on
    # POST /orchestrator/events, GET /orchestrator/runs/{id}/actions and
    # POST /orchestrator/runs/{id}/actions/{aid}/result, never anywhere else. SecretStr so
    # a repr of Settings never shows it. Unset = those routes take the operator key only.
    orchestrator_db_path: str = "orchestrator.db"
    orchestrator_intake_key: Optional[SecretStr] = None
    orchestrator_run_retention_days: int = 365   # run / step / event / approval / action rows
    orchestrator_io_retention_days: int = 90     # redacted I/O summaries nulled past this age

    # Compliance audit agent (v1.88.0). Weekly, mechanical, report-only (src/services/audit_*.py);
    # reports live in orchestrator.db. STRIPE_AUDIT_KEY is a DISTINCT restricted READ-ONLY Stripe key
    # (Customers:read, Subscriptions:read, Webhook Endpoints:read) used only for reconciliation;
    # unset = every stripe.* check reports n/a "not configured". SecretStr so a repr never shows it.
    stripe_audit_key: Optional[SecretStr] = None
    # v1.89.4: optional pepper for the deletion suppression marker, held outside billing.db. When set,
    # new markers are keyed with HMAC(pepper, db salt) and record scheme "pepper". Back it up: losing it
    # makes peppered markers uncheckable. Unset = markers keyed by the per-database salt alone.
    suppression_hash_key: Optional[SecretStr] = None
    audit_llm_summary: bool = False                 # one optional bounded executive-summary call
    audit_summary_model: str = "claude-haiku-5-5"   # model for that call (spend: orch_spend, compliance_audit)
    audit_report_retention_days: int = 365          # reports (and their check rows) purged past this age
    audit_escalation_max_age_days: int = 7          # open owner escalations older than this -> warn
    audit_stale_price_pct_warn: float = 10.0        # stale confirmed prices above this % -> warn
    audit_disabled_checks: str = ""                 # comma list of check ids reported n/a "disabled"
    # Document writer (v1.89.0). Operator-only artefacts (src/services/docs_*.py); one bounded draft call per
    # document, spend recorded in the orchestrator ledger under document_generate. Budgets live on the
    # workflow definition and are owner-adjustable through PUT /orchestrator/settings.
    docs_default_model: str = "claude-haiku-5-5"    # drafting model unless the request asks for the premium one
    docs_premium_model: str = "claude-sonnet-5-5"   # selectable per request (premium=true)
    docs_artifact_retention_days: int = 30          # stored artefacts are purged past this age
    docs_data_only_default: bool = False            # true = templated prose and zero LLM calls unless asked otherwise

    # v1.82.1: back to "forbid" so an unknown .env key fails at startup instead of being
    # silently ignored; retired keys are filtered out first (RETIRED_ENV_KEYS). Process
    # environment variables were never affected: only names matching a field are read.
    model_config = {
        "env_file": ".env",
        "case_sensitive": False,
        "extra": "forbid",
    }

    @classmethod
    def settings_customise_sources(
        cls, settings_cls, init_settings, env_settings, dotenv_settings, file_secret_settings
    ):
        return (
            init_settings,
            env_settings,
            _WithoutRetiredKeys(settings_cls, dotenv_settings),
            file_secret_settings,
        )


settings = Settings()
