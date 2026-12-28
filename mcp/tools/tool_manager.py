"""Tool management for MCP server."""
from typing import Dict, Any, Optional
from src.services.client_models import recognised_client_ids
from src.services.cost_calculator import MAX_COMPARE_MODELS, PERIODS
from src.services.pricing_aggregator import PricingAggregatorService
from mcp.tools.get_all_pricing import DEFAULT_DETAIL, DETAIL_LEVELS, GetAllPricingTool
from mcp.tools.estimate_cost import EstimateCostTool
from mcp.tools.compare_costs import CompareCostsTool
from mcp.tools.get_performance_metrics import GetPerformanceMetricsTool
from mcp.tools.get_use_cases import GetUseCasesTool
from mcp.tools.get_telemetry import GetTelemetryTool
from mcp.tools.get_pricing_history import GetPricingHistoryTool
from mcp.tools.get_pricing_trends import GetPricingTrendsTool
from mcp.tools.register_price_alert import RegisterPriceAlertTool
from mcp.tools.list_price_alerts import ListPriceAlertsTool
from mcp.tools.delete_price_alert import DeletePriceAlertTool
from mcp.tools.manage_price_alert import ManagePriceAlertTool
from mcp.tools.get_pricing_export_url import GetPricingExportUrlTool
from mcp.tools.list_conversations import ListConversationsTool
from mcp.tools.delete_conversation import DeleteConversationTool
from mcp.tools.ask_agent import AskAgentTool
from mcp.tools.get_ide_pricing import GetIDEPricingTool
from mcp.tools.predict_cost import PredictCostTool
from mcp.tools.optimize_workload import OptimizeWorkloadTool
from mcp.tools.recommend_model import RecommendModelTool
from mcp.tools.check_price_drift import CheckPriceDriftTool
from mcp.tools.get_data_quality import GetDataQualityTool
from mcp.tools.get_cache_stats import GetCacheStatsTool
from mcp.tools.record_usage import RecordUsageTool
from mcp.tools.get_usage_summary import GetUsageSummaryTool
from mcp.tools.analyze_session_usage import AnalyzeSessionUsageTool
from mcp.tools.import_session_usage import ImportSessionUsageTool
from mcp.tools.register_budget_alert import RegisterBudgetAlertTool
from mcp.tools.list_budget_alerts import ListBudgetAlertsTool
from mcp.tools.delete_budget_alert import DeleteBudgetAlertTool
from mcp.tools.dispatch import DispatchTool
from mcp.tools.support_chat import SupportChatTool
from mcp.tools.tool_labels import label_fields
from src.services.currency import SUPPORTED_CURRENCIES
from src.models.dispatch import DispatchPolicy
from src.models.pricing import SMALL_MAX_BILLION
from mcp.caller import ANONYMOUS, OPERATOR_ONLY_NOTE, PUBLIC, McpCaller, authorize

# v1.85.0 — optional on the three model-selection tools. Always pass it so the
# answer only names models your tool can run.
_CLIENT_PROPERTIES = {
    "client": {
        "type": "string",
        "description": (
            "Your MCP client / coding tool, so only models it can run are considered. "
            f"Recognised: {', '.join(recognised_client_ids())}. Case- and "
            "separator-insensitive ('Claude Code' = claude_code). Order: explicit client > "
            "legacy ide_context > client inferred from the MCP handshake (hosted server, best "
            "effort) > none. Unknown names return an unfiltered result plus a note."
        ),
    },
}

_CLIENT_SENTENCE = (
    " Pass client (e.g. 'claude_code', 'cursor', 'github_copilot', 'cline') so the answer "
    "is restricted to models that tool can run; omit it and the hosted server tries to infer "
    "it from the MCP handshake, otherwise every priceable model is considered. An explicit "
    "client always wins."
)

# v1.76.0 — optional on the five pricing-output tools. MCP never detects a
# location (no visitor IP on STDIO); omitting both yields exactly the USD output.
_LOCALE_PROPERTIES = {
    "currency": {
        "type": "string",
        "enum": list(SUPPORTED_CURRENCIES),
        "description": (
            "Optional ISO-4217 code to convert prices into, alongside the canonical USD figures. "
            "Beats country. Unsupported codes return success=false listing the supported set."
        ),
    },
    "country": {
        "type": "string",
        "description": (
            "Optional ISO-3166 alpha-2 country whose currency to use (e.g. DE -> EUR, IN -> INR). "
            "A country whose currency is unsupported yields USD with fallback_to_usd=true."
        ),
        "minLength": 2,
        "maxLength": 2,
    },
}

# v1.80.0 — transports a ToolManager can serve. STDIO is a local process with no
# connection credential, so tools that need one (dispatch) refuse there with guidance.
TRANSPORT_HTTP = "http"
TRANSPORT_STDIO = "stdio"

# v1.108.0 — the tools a connection lists when it asks for the short list (POST /mcp?tools=short,
# or LLM_PRICING_TOOLS=short for the local server): choosing a model and pricing it. Every other
# tool stays callable by name. Without that setting a connection lists every tool, as before
# (docs/BACKWARDS_COMPATIBILITY.md: hiding a tool from an existing setup would break it).
SHORT_LIST = "short"
SHORT_LIST_TOOLS = (
    "recommend_model",
    "compare_costs",
    "estimate_cost",
    "predict_cost",
    "optimize_workload",
    "get_all_pricing",
    "get_pricing_trends",
    "get_ide_pricing",
)


def wants_short_list(value: Optional[str]) -> bool:
    """True only for 'short'; anything else keeps the full list, so a typo never hides a tool."""
    return (value or "").strip().lower() == SHORT_LIST


_OBJECTIVES = list(DispatchPolicy.model_fields["objective"].annotation.__args__)


def _number(description: str, **limits) -> Dict[str, Any]:
    return {"type": "number", "description": description, **limits}


# v1.95.0 — shared by the tools that pick a model for the caller.
_INCLUDE_RESTRICTED = {
    "include_restricted": {
        "type": "boolean",
        "description": (
            "Also consider models only organizations approved by the maker can use, such as "
            "Claude Mythos (default: false)"
        ),
        "default": False,
    },
}


# v1.122.0 — shared by the tools that price a given number of tokens.
_VOLUME_PROPERTIES = {
    "requests": {
        "type": "number", "exclusiveMinimum": 0,
        "description": (
            "How many such requests are sent in each period given in per. The token counts are then for ONE request, "
            "and over_time and answer hold the cost a day, a month and a year"
        ),
    },
    "per": {"type": "string", "enum": list(PERIODS), "description": "The period that requests counts, such as 'day'"},
}


# v1.124.0 — what else is on the bill, shared by the tools that estimate a cost.
_THINKING_PROPERTY = {
    "thinking_tokens": {
        "type": "integer", "minimum": 0,
        "description": (
            "Tokens the model thinks before it answers, billed as output. Pass it only when the user gave a number "
            "or agreed to one, and leave it out when the output tokens already include thinking"
        ),
    },
}
_BATCH_PROPERTY = {
    "batch": {
        "type": "boolean",
        "description": "Send it as a batch job: the answers come later, often at half the price (default: false)",
    },
}
_REUSED_PROPERTY = {
    "cached_input_tokens": {
        "type": "integer", "minimum": 0,
        "description": "The part of input_tokens that was sent before and is billed at the price for reused input",
    },
}


# v1.114.0 — shared by the tools that can keep to small models.
_MAX_SIZE_PROPERTY = {
    "type": "number", "exclusiveMinimum": 0, "maximum": SMALL_MAX_BILLION,
    "description": (
        f"Only models with a recorded size of at most this many billion parameters. {SMALL_MAX_BILLION} means every "
        "small language model. Models without a recorded size are left out"
    ),
}


# v1.80.0 — the `dispatch` policy object, hand-written inline (no $ref) so every MCP client
# renders it. Mirrors DispatchPolicy / FailoverPolicy / ShadowPolicy field for field
# (tests/test_mcp_dispatch.py pins the property sets); the same pydantic models validate it.
_DISPATCH_POLICY_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "description": (
        "Dispatch policy — the same object as the HTTP `dispatch` body field "
        "(OpenAI SDK extra_body={'dispatch': {...}}). Omit for the balanced objective with failover on."
    ),
    "properties": {
        "objective": {
            "type": "string", "enum": _OBJECTIVES, "default": "balanced",
            "description": "Objective preset used to order eligible candidates ('pinned' needs pinned_model)",
        },
        "min_quality_score": _number("Quality floor 0-100, where GPT-5 is 75 (hard guarantee, incl. failover)", minimum=0, maximum=100),
        "max_cost_per_1m_tokens": _number("Blended $/1M-token ceiling", exclusiveMinimum=0),
        "min_context_window": {"type": "integer", "exclusiveMinimum": 0,
                               "description": "Minimum context window in tokens"},
        "task_type": {"type": "string", "maxLength": 100,
                      "description": "Task type (inferred from the messages when omitted)"},
        "preferred_provider": {"type": "string", "maxLength": 100,
                               "description": "Provider that gets the router's preference boost"},
        "exclude_reasoning_models": {"type": "boolean", "default": False,
                                     "description": "Drop reasoning/thinking models"},
        "include_restricted": {"type": "boolean", "default": False,
                               "description": "Also consider models only organizations approved by the maker can "
                                              "use; naming one in pinned_model or allow does the same for it"},
        "allow": {"type": "array", "maxItems": 100, "items": {"type": "string", "maxLength": 200},
                  "description": "Only these models or 'provider:<name>' entries may be dispatched"},
        "deny": {"type": "array", "maxItems": 100, "items": {"type": "string", "maxLength": 200},
                 "description": "Never dispatch these models or 'provider:<name>' entries"},
        "max_request_cost_usd": _number(
            "Max estimated USD for this request (prompt tokens x input price + max_tokens x output price); "
            "with a shadow the cap covers primary + shadow", exclusiveMinimum=0,
        ),
        "failover": {
            "type": "object",
            "description": "Reliability knobs for the dispatch loop",
            "properties": {
                "enabled": {"type": "boolean", "default": True,
                            "description": "Re-dispatch to the next-best candidate on a retryable failure"},
                "max_attempts": {"type": "integer", "minimum": 1, "maximum": 10,
                                 "description": "Upper bound on provider attempts (server default 3)"},
                "timeout_ms": {"type": "integer", "minimum": 100, "maximum": 600000,
                               "description": "Per-attempt provider timeout in ms (server default 30000)"},
            },
        },
        "pinned_model": {"type": "string", "maxLength": 200,
                         "description": "Required when objective is 'pinned'; exactly one model"},
        "shadow": {
            "type": "object",
            "description": "Optional shadow A/B run; give exactly one of model / objective. Its text is discarded",
            "properties": {
                "model": {"type": "string", "maxLength": 200, "description": "Catalogue model name to shadow with"},
                "objective": {"type": "string", "enum": [o for o in _OBJECTIVES if o != "pinned"],
                              "description": "Shadow with the top other candidate under this objective"},
            },
        },
        "request_id": {"type": "string", "maxLength": 200, "description": "Idempotency key for the spend record"},
        "session_id": {"type": "string", "maxLength": 200, "description": "Session tag for the usage ledger"},
        "currency": {"type": "string", "enum": list(SUPPORTED_CURRENCIES),
                     "description": "Also present receipt money figures in this ISO-4217 currency"},
        "country": {"type": "string", "description": "ISO-3166 alpha-2 country whose currency to present"},
    },
}


class ToolManager:
    """Manages all MCP tools and their metadata."""

    def __init__(self, aggregator: Optional[PricingAggregatorService] = None, transport: str = TRANSPORT_HTTP):
        """Initialize all tools.

        Args:
            aggregator: Shared PricingAggregatorService instance to hand to
                every pricing-dependent tool, so STDIO and HTTP MCP transports
                share one process-wide pricing cache with each other and with
                the REST API (see src.services.pricing_aggregator.get_pricing_aggregator).
                Defaults to None, in which case each tool falls back to
                constructing its own instance — unchanged behavior for direct
                no-arg construction (e.g. in tests).
            transport: TRANSPORT_HTTP (default) or TRANSPORT_STDIO (v1.80.0). On STDIO a
                tool that declares ``stdio_refusal()`` (dispatch) returns that refusal
                instead of running, since a local process has no connection credential.
        """
        self.aggregator = aggregator
        self.transport = transport
        self.tools: Dict[str, Any] = {}
        self._register_tools()

    def _register_tools(self):
        """Register all available tools."""
        self.tools = {
            "get_all_pricing": {
                "instance": GetAllPricingTool(aggregator=self.aggregator),
                "name": "get_all_pricing",
                "description": (
                    "Get current pricing for all LLM models from all providers: input and output price "
                    "per 1M tokens, as a short list. Narrow it with provider, model_contains or max_size_billion (15 = small models). For every "
                    "field (cached price, context window, speed, use cases, price source and date) pass "
                    "detail='full' and narrow it too: the whole catalogue in full is too large for most "
                    "AI assistants."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "detail": {
                            "type": "string", "enum": list(DETAIL_LEVELS), "default": DEFAULT_DETAIL,
                            "description": "'short': input and output price only. 'full': every field of every model",
                        },
                        "provider": {"type": "string",
                                     "description": "Only this provider (case-insensitive, e.g. 'OpenAI')"},
                        "model_contains": {"type": "string",
                                           "description": "Only models whose name contains this text"},
                        "max_size_billion": _MAX_SIZE_PROPERTY,
                        **_LOCALE_PROPERTIES,
                    },
                    "required": [],
                },
            },
            "estimate_cost": {
                "instance": EstimateCostTool(aggregator=self.aggregator),
                "name": "estimate_cost",
                "description": (
                    "Estimate the cost of using a specific LLM model. When several providers sell "
                    "it, the estimate uses the cheapest and provider_options lists them all. Higher prices for "
                    "long prompts are counted. assumes says what the figure leaves out, so tell the user. For a cost "
                    "a day, a month or a year, pass requests and per: the sum is done here."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "model_name": {
                            "type": "string",
                            "description": "Name of the LLM model (e.g., 'gpt-4', 'claude-3-opus')",
                        },
                        "input_tokens": {
                            "type": "integer",
                            "description": "Number of input tokens",
                            "minimum": 0,
                        },
                        "output_tokens": {
                            "type": "integer",
                            "description": "Number of output tokens",
                            "minimum": 0,
                        },
                        **_THINKING_PROPERTY,
                        **_REUSED_PROPERTY,
                        **_BATCH_PROPERTY,
                        **_VOLUME_PROPERTIES,
                        **_LOCALE_PROPERTIES,
                    },
                    "required": ["model_name", "input_tokens", "output_tokens"],
                },
            },
            "compare_costs": {
                "instance": CompareCostsTool(aggregator=self.aggregator),
                "name": "compare_costs",
                "description": (
                    "Compare costs for multiple LLM models. Every named model is priced, at its "
                    "cheapest provider when several sell it (provider_options lists them all). Higher prices for "
                    "long prompts are counted. assumes says what the figures leave out, so tell the user. For costs a day, "
                    "a month or a year, pass requests and per. Pass "
                    "client (e.g. 'claude_code') to also flag each model runnable_in_client "
                    "(it never filters here). Recognised clients: "
                    + ", ".join(recognised_client_ids()) + "."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "model_names": {
                            "type": "array",
                            "items": {"type": "string"},
                            "maxItems": MAX_COMPARE_MODELS,
                            "description": f"List of model names to compare (at most {MAX_COMPARE_MODELS})",
                        },
                        "input_tokens": {
                            "type": "integer",
                            "description": "Number of input tokens",
                            "minimum": 0,
                        },
                        "output_tokens": {
                            "type": "integer",
                            "description": "Number of output tokens",
                            "minimum": 0,
                        },
                        **_THINKING_PROPERTY,
                        **_REUSED_PROPERTY,
                        **_BATCH_PROPERTY,
                        **_VOLUME_PROPERTIES,
                        **_CLIENT_PROPERTIES,
                        **_LOCALE_PROPERTIES,
                    },
                    "required": ["model_names", "input_tokens", "output_tokens"],
                },
            },
            "get_performance_metrics": {
                "instance": GetPerformanceMetricsTool(aggregator=self.aggregator),
                "name": "get_performance_metrics",
                "description": (
                    "Get performance metrics (throughput, latency, context window) for models. Throughput and "
                    "latency are estimates unless speed_source_kind is 'measured'; estimates are never ranked"
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "provider": {
                            "type": "string",
                            "description": "Optional provider filter (e.g., 'openai', 'anthropic')",
                        },
                        "include_cost": {
                            "type": "boolean",
                            "description": "Include cost metrics in response (default: true)",
                            "default": True,
                        },
                    },
                    "required": [],
                },
            },
            "get_use_cases": {
                "instance": GetUseCasesTool(aggregator=self.aggregator),
                "name": "get_use_cases",
                "description": "Get recommended use cases and strengths for LLM models",
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "provider": {
                            "type": "string",
                            "description": "Optional provider filter",
                        },
                        **_LOCALE_PROPERTIES,
                    },
                    "required": [],
                },
            },
            "get_telemetry": {
                "instance": GetTelemetryTool(),
                "name": "get_telemetry",
                "description": (
                    "Get MCP server telemetry and usage statistics including "
                    "tool usage, response times, and error rates"
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "include_details": {
                            "type": "boolean",
                            "description": "Include detailed statistics (default: true)",
                            "default": True,
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum items per category (default: 10, max: 50)",
                            "default": 10,
                            "minimum": 1,
                            "maximum": 50,
                        },
                    },
                    "required": [],
                },
            },
            "get_pricing_history": {
                "instance": GetPricingHistoryTool(),
                "name": "get_pricing_history",
                "description": (
                    "Query historical pricing snapshots recorded over time. "
                    "Use this to look up past prices for a model or provider, "
                    "or to see how prices have changed over a given number of days."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "model_name": {
                            "type": "string",
                            "description": "Filter by model name (e.g. 'gpt-4o'). Omit for all models.",
                        },
                        "provider": {
                            "type": "string",
                            "description": "Filter by provider (e.g. 'openai'). Omit for all providers.",
                        },
                        "days": {
                            "type": "integer",
                            "description": "Look-back window in days (default: 30, max: 365)",
                            "default": 30,
                            "minimum": 1,
                            "maximum": 365,
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum number of snapshot rows to return (default: 50, max: 500)",
                            "default": 50,
                            "minimum": 1,
                            "maximum": 500,
                        },
                    },
                    "required": [],
                },
            },
            "get_pricing_trends": {
                "instance": GetPricingTrendsTool(),
                "name": "get_pricing_trends",
                "description": (
                    "Find models whose prices changed the most over a given period. "
                    "Returns models sorted by absolute percentage price change with a "
                    "direction label ('increased', 'decreased', or 'unchanged'). "
                    "Use this to answer questions like 'which models got cheaper this month?' "
                    "or 'which providers raised prices recently?'"
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "days": {
                            "type": "integer",
                            "description": "Look-back window in days (default: 30, max: 365)",
                            "default": 30,
                            "minimum": 1,
                            "maximum": 365,
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum models to return (default: 20, max: 100)",
                            "default": 20,
                            "minimum": 1,
                            "maximum": 100,
                        },
                    },
                    "required": [],
                },
            },
            "register_price_alert": {
                "instance": RegisterPriceAlertTool(),
                "name": "register_price_alert",
                "description": (
                    "Register a webhook URL to receive notifications when a model's price "
                    "changes by more than a specified percentage. Optionally scope the alert "
                    "to a specific provider or model. Returns the alert ID and a one-time "
                    "alert_token needed to view or delete it via manage_price_alert. No key needed; with "
                    "a service key on the connection the alert is also linked to that account."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": (
                                "Public https webhook URL to POST when the alert fires "
                                "(no private, internal or loopback hosts; redirects are not followed)"
                            ),
                        },
                        "threshold_pct": {
                            "type": "number",
                            "description": "Minimum absolute % price change to trigger the alert (default: 5.0)",
                            "default": 5.0,
                        },
                        "provider": {
                            "type": "string",
                            "description": "Limit to a specific provider (e.g. 'openai'). Omit for all.",
                        },
                        "model_name": {
                            "type": "string",
                            "description": "Limit to a specific model name. Omit for all models.",
                        },
                    },
                    "required": ["url"],
                },
            },
            "list_price_alerts": {
                "instance": ListPriceAlertsTool(),
                "name": "list_price_alerts",
                "description": (
                    "List all registered price-change webhook alerts with their IDs and settings. "
                    f"{OPERATOR_ONLY_NOTE}"
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            },
            "delete_price_alert": {
                "instance": DeletePriceAlertTool(),
                "name": "delete_price_alert",
                "description": (
                    "Delete a registered price-change alert by its ID. "
                    f"{OPERATOR_ONLY_NOTE}"
                    " To view or delete an alert you registered yourself, use manage_price_alert"
                    " with the alert_token from registration."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "alert_id": {
                            "type": "integer",
                            "description": "The ID of the alert to delete (from list_price_alerts or register_price_alert)",
                        },
                    },
                    "required": ["alert_id"],
                },
            },
            "manage_price_alert": {
                "instance": ManagePriceAlertTool(),
                "name": "manage_price_alert",
                "description": (
                    "View or delete the one price-change alert you registered, using the "
                    "alert_token that register_price_alert returned once. No API key needed: "
                    "the alert_token is the credential and is scoped to exactly that alert. "
                    "action 'view' returns its id, url, threshold_pct, provider, model_name and "
                    "created_at; action 'delete' stops it. A token that matches nothing gets "
                    "the same invalid_alert_token refusal whether or not any alert exists. "
                    "Alerts registered before v1.81.0 have no token and are removed via the operator."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "action": {
                            "type": "string",
                            "enum": ["view", "delete"],
                            "description": "'view' to see the alert, 'delete' to stop it",
                        },
                        "alert_token": {
                            "type": "string",
                            "description": (
                                "the alert_token returned once by register_price_alert; "
                                "never put it in a URL"
                            ),
                        },
                    },
                    "required": ["action", "alert_token"],
                },
            },
            "get_pricing_export_url": {
                "instance": GetPricingExportUrlTool(),
                "name": "get_pricing_export_url",
                "description": (
                    "Generate a download URL for the pricing history export. "
                    "Returns a URL the user can open in their browser to download "
                    "snapshot history as CSV (for spreadsheets) or JSON (for code). "
                    "Use this when the user asks to export, download, or save pricing data."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "format": {
                            "type": "string",
                            "description": "Output format: 'csv' (default) or 'json'",
                            "enum": ["csv", "json"],
                            "default": "csv",
                        },
                        "model_name": {
                            "type": "string",
                            "description": "Filter by model name (optional)",
                        },
                        "provider": {
                            "type": "string",
                            "description": "Filter by provider (optional)",
                        },
                        "days": {
                            "type": "integer",
                            "description": "Look-back window in days (default: 30, max: 365)",
                            "default": 30,
                            "minimum": 1,
                            "maximum": 365,
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Max rows to export (default: 10000, max: 100000)",
                            "default": 10000,
                            "minimum": 1,
                            "maximum": 100000,
                        },
                    },
                    "required": [],
                },
            },
            "list_conversations": {
                "instance": ListConversationsTool(),
                "name": "list_conversations",
                "description": (
                    "List stored chat conversation sessions with their IDs, last-updated "
                    "timestamp, turn count, and a preview of the most recent user message. "
                    "Use this when the user asks to see their past conversations or chat history. "
                    f"{OPERATOR_ONLY_NOTE}"
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "limit": {
                            "type": "integer",
                            "description": "Maximum number of conversations to return (default: 20, max: 100)",
                            "default": 20,
                            "minimum": 1,
                            "maximum": 100,
                        },
                    },
                    "required": [],
                },
            },
            "delete_conversation": {
                "instance": DeleteConversationTool(),
                "name": "delete_conversation",
                "description": (
                    "Delete a specific chat conversation by its ID. "
                    "Use when the user asks to delete, clear, or remove a past conversation. "
                    "Use list_conversations first to find the conversation ID. "
                    f"{OPERATOR_ONLY_NOTE}"
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "conversation_id": {
                            "type": "string",
                            "description": "The ID of the conversation to delete",
                        },
                    },
                    "required": ["conversation_id"],
                },
            },
            "get_ide_pricing": {
                "instance": GetIDEPricingTool(),
                "name": "get_ide_pricing",
                "description": (
                    "Get subscription pricing for AI coding IDE tools: GitHub Copilot, Cursor, "
                    "Windsurf, Claude.ai, JetBrains AI, Amazon Q Developer, and Tabnine. "
                    "Returns monthly subscription cost, inline completion support, context window, "
                    "and per-tool strengths. Use this when the user asks to compare IDE AI tools, "
                    "subscription-based coding assistants, or wants to know which IDE AI fits their budget."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "provider": {
                            "type": "string",
                            "description": (
                                "Filter by provider name (partial match, case-insensitive). "
                                "Examples: 'GitHub Copilot', 'Cursor', 'Windsurf', 'JetBrains', 'Amazon Q', 'Tabnine'"
                            ),
                        },
                        "max_monthly": {
                            "type": "number",
                            "description": "Only return plans at or below this monthly USD price (e.g. 20 for $20/mo)",
                            "minimum": 0,
                        },
                        "inline_only": {
                            "type": "boolean",
                            "description": "If true, only return tools that support real-time inline code completion",
                            "default": False,
                        },
                    },
                    "required": [],
                },
            },
            "predict_cost": {
                "instance": PredictCostTool(aggregator=self.aggregator),
                "name": "predict_cost",
                "description": (
                    "Predict the real cost of an LLM call from your actual prompt text — "
                    "no need to know token counts in advance. Counts tokens locally, infers "
                    "the task type (or accepts one explicitly), estimates output length from "
                    "empirical I/O profiles, and returns all models ranked cheapest-first with "
                    "effective cost after prompt-cache savings. Also surfaces the best "
                    "quality-per-dollar pick. Use this before making any LLM API call to avoid "
                    "surprise bills. Pass effort to also see what one attempt at a coding task cost at "
                    "that level in a published test."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "prompt": {
                            "type": "string",
                            "description": "The actual prompt text to cost-estimate (required)",
                        },
                        "task_type": {
                            "type": "string",
                            "description": (
                                "Task type for output-length estimation. Auto-inferred from prompt "
                                "if omitted. Options: classification, extraction, summarization, qa, "
                                "code_generation, translation, chat, content_generation, reasoning, "
                                "function_calling, data_analysis, rewrite"
                            ),
                            "enum": [
                                "classification", "extraction", "summarization", "qa",
                                "code_generation", "translation", "chat", "content_generation",
                                "reasoning", "function_calling", "data_analysis", "rewrite",
                            ],
                        },
                        "top_n": {
                            "type": "integer",
                            "description": "Number of models to return, ranked cheapest-first (default: 10, max: 50)",
                            "default": 10,
                            "minimum": 1,
                            "maximum": 50,
                        },
                        "cache_hit_ratio": {
                            "type": "number",
                            "description": (
                                "Fraction of calls that hit the prompt cache (0–1). "
                                "Set this if you have a large reusable system prompt. "
                                "Savings use each model's own published cached-input price; "
                                "a model without one gets no savings. Default: 0"
                            ),
                            "default": 0.0,
                            "minimum": 0.0,
                            "maximum": 1.0,
                        },
                        **_THINKING_PROPERTY,
                        **_BATCH_PROPERTY,
                        "effort": {
                            "type": "string",
                            "description": (
                                "Effort level to compare published task costs at (optional). Fills "
                                "published_task_costs; the estimate and the ranking stay the same"
                            ),
                            "enum": ["low", "medium", "high", "xhigh", "max"],
                        },
                        "require_function_calling": {
                            "type": "boolean",
                            "description": "Only include models that support function/tool calling (default: false)",
                            "default": False,
                        },
                        "require_vision": {
                            "type": "boolean",
                            "description": "Only include models that support image/vision input (default: false)",
                            "default": False,
                        },
                        "min_context_tokens": {
                            "type": "integer",
                            "description": "Minimum context window size required in tokens (optional)",
                            "minimum": 1,
                        },
                        **_INCLUDE_RESTRICTED,
                    },
                    "required": ["prompt"],
                },
            },
            "optimize_workload": {
                "instance": OptimizeWorkloadTool(aggregator=self.aggregator),
                "name": "optimize_workload",
                "description": (
                    "Optimise a multi-task LLM workload by assigning the cheapest qualifying "
                    "model to each task instead of running everything through one model. "
                    "Takes a list of workloads (task type + monthly volume + optional quality "
                    "floor and capability requirements) and returns a per-task model allocation, "
                    "the total monthly cost, and the saving versus the best single-model "
                    "deployment. If a monthly budget is given, leftover headroom is spent on the "
                    "most cost-efficient quality upgrades. Use when the user asks how to cut LLM "
                    "spend across several task types, or whether tiered model routing is worth it."
                    + _CLIENT_SENTENCE
                    + " Recognised clients: " + ", ".join(recognised_client_ids()) + "."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "workloads": {
                            "type": "array",
                            "description": "One entry per task type in the workload mix",
                            "minItems": 1,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "task_type": {
                                        "type": "string",
                                        "description": "Task category driving the input/output token ratio",
                                        "enum": [
                                            "classification", "extraction", "summarization", "qa",
                                            "code_generation", "translation", "chat",
                                            "content_generation", "reasoning", "function_calling",
                                            "data_analysis", "rewrite",
                                        ],
                                    },
                                    "monthly_requests": {
                                        "type": "integer",
                                        "description": "Expected requests per month for this task",
                                        "minimum": 0,
                                    },
                                    "avg_input_tokens": {
                                        "type": "integer",
                                        "description": "Average prompt size in tokens (default: 500)",
                                        "default": 500,
                                        "minimum": 1,
                                    },
                                    "avg_output_tokens": {
                                        "type": "integer",
                                        "description": (
                                            "Average completion size in tokens. Derived from the "
                                            "task profile when omitted."
                                        ),
                                        "minimum": 1,
                                    },
                                    "min_quality_score": {
                                        "type": "number",
                                        "description": "Quality floor (0-100, where GPT-5 is 75) for this task specifically",
                                        "minimum": 0,
                                        "maximum": 100,
                                    },
                                    "require_function_calling": {
                                        "type": "boolean",
                                        "description": "Task needs tool/function calling (default: false)",
                                        "default": False,
                                    },
                                    "require_vision": {
                                        "type": "boolean",
                                        "description": "Task needs image input (default: false)",
                                        "default": False,
                                    },
                                    "min_context_tokens": {
                                        "type": "integer",
                                        "description": "Minimum context window required for this task",
                                        "minimum": 1,
                                    },
                                    "label": {
                                        "type": "string",
                                        "description": "Friendly name for this workload in the output",
                                    },
                                },
                                "required": ["task_type", "monthly_requests"],
                            },
                        },
                        "monthly_budget_usd": {
                            "type": "number",
                            "description": (
                                "Total monthly budget in USD. Leftover headroom is spent on the "
                                "most cost-efficient quality upgrades."
                            ),
                            "exclusiveMinimum": 0,
                        },
                        "min_quality_score": {
                            "type": "number",
                            "description": "Global quality floor (0-100, where GPT-5 is 75) applied to every workload",
                            "minimum": 0,
                            "maximum": 100,
                        },
                        **_INCLUDE_RESTRICTED,
                        **_CLIENT_PROPERTIES,
                    },
                    "required": ["workloads"],
                },
            },
            "recommend_model": {
                "instance": RecommendModelTool(aggregator=self.aggregator),
                "name": "recommend_model",
                "description": (
                    "Which model, and for coding which effort level, to start with for a task described in "
                    "plain words. Pass the user's own words as description and show them `answer`: it is the "
                    "same short answer that the npm pick command, GET /pick and the website chat give. "
                    "Coding is answered from a published coding test. Other work has no test here, so it rests on "
                    "price and a general quality score, and `answer` says so. Picks the cheapest within 10% of "
                    "the top score, or the top score for demanding work such as research or contracts; with "
                    "max_cost_per_1m_tokens, the highest score at that price or "
                    "less; with min_quality_score, the cheapest that scores that much. "
                    "Returns the best match plus up to 3 alternatives. Read-only — use "
                    "predict_cost first if you also want per-model cost estimates for an actual "
                    "prompt, and optimize_workload if you have several distinct task types to "
                    "route at once. Restricts (not just boosts) the candidate set to models your "
                    "client can run before ranking."
                    + _CLIENT_SENTENCE
                    + " Recognised clients: " + ", ".join(recognised_client_ids()) + "."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "description": {
                            "type": "string",
                            "description": (
                                "The user's own words for the work, e.g. 'fix a python bug' or "
                                "'write a sales email'. Do not reword them: the words decide the answer"
                            ),
                        },
                        "task_type": {
                            "type": "string",
                            "description": (
                                "Leave this out unless the user names a type: it also drops models not "
                                "described as made for it. Options: classification, extraction, "
                                "summarization, qa, code_generation, translation, chat, "
                                "content_generation, reasoning, function_calling, data_analysis, "
                                "rewrite"
                            ),
                            "enum": [
                                "classification", "extraction", "summarization", "qa",
                                "code_generation", "translation", "chat", "content_generation",
                                "reasoning", "function_calling", "data_analysis", "rewrite",
                            ],
                        },
                        "max_cost_per_1m_tokens": {
                            "type": "number",
                            "description": "Maximum acceptable average cost per 1M tokens (USD)",
                            "minimum": 0,
                        },
                        "min_quality_score": {
                            "type": "number",
                            "description": "Minimum quality score (0-100, half the Epoch Capabilities Index; GPT-5 is 75)",
                            "minimum": 0,
                            "maximum": 100,
                        },
                        "min_context_window": {
                            "type": "integer",
                            "description": "Minimum required context window size (tokens)",
                            "minimum": 0,
                        },
                        "max_size_billion": _MAX_SIZE_PROPERTY,
                        "preferred_provider": {
                            "type": "string",
                            "description": "Preferred provider name (10% score boost applied)",
                        },
                        "prefer_low_latency": {
                            "type": "boolean",
                            "description": (
                                "Prioritise models with a lower measured latency (default: false). "
                                "Estimated speeds are ignored"
                            ),
                            "default": False,
                        },
                        "exclude_reasoning_models": {
                            "type": "boolean",
                            "description": "Exclude slow thinking/reasoning models (default: false)",
                            "default": False,
                        },
                        **_INCLUDE_RESTRICTED,
                        **_CLIENT_PROPERTIES,
                        "ide_context": {
                            "type": "string",
                            "description": "Deprecated alias of client (same values, same meaning).",
                        },
                        "monthly_budget_usd": {
                            "type": "number",
                            "description": (
                                "Monthly spend ceiling in USD. Combined with "
                                "estimated_monthly_requests, avg_input_tokens, and "
                                "avg_output_tokens to hard-filter models that would exceed it."
                            ),
                            "exclusiveMinimum": 0,
                        },
                        "estimated_monthly_requests": {
                            "type": "integer",
                            "description": "Estimated requests per month (default: 1000)",
                            "default": 1000,
                            "minimum": 1,
                        },
                        "avg_input_tokens": {
                            "type": "integer",
                            "description": "Average input tokens per request (default: 500)",
                            "default": 500,
                            "minimum": 1,
                        },
                        "avg_output_tokens": {
                            "type": "integer",
                            "description": "Average output tokens per request (default: 200)",
                            "default": 200,
                            "minimum": 1,
                        },
                        **_LOCALE_PROPERTIES,
                    },
                    "required": ["description"],
                },
            },
            "check_price_drift": {
                "instance": CheckPriceDriftTool(aggregator=self.aggregator),
                "name": "check_price_drift",
                "description": (
                    "Audit this server's own pricing data against an external reference "
                    "registry. Prices here are hand-maintained and go stale silently; a price "
                    "that disagrees with the registry by more than the threshold is "
                    "automatically withheld from serving the moment it's detected, not just "
                    "when this tool runs. This reports what's currently withheld and why. The "
                    "price value itself is never overwritten by the registry. Use when the "
                    "user asks whether the pricing data is accurate or up to date, or wants to "
                    "audit a specific provider's rates."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "threshold_pct": {
                            "type": "number",
                            "description": "Minimum % difference to report (default: 5)",
                            "default": 5.0,
                            "minimum": 0,
                        },
                        "provider": {
                            "type": "string",
                            "description": "Limit the audit to one provider (partial, case-insensitive)",
                        },
                        "limit": {
                            "type": "integer",
                            "description": "Maximum findings to return (default: 50, max: 200)",
                            "default": 50,
                            "minimum": 1,
                            "maximum": 200,
                        },
                    },
                    "required": [],
                },
            },
            "get_data_quality": {
                "instance": GetDataQualityTool(aggregator=self.aggregator),
                "name": "get_data_quality",
                "description": (
                    "Report an aggregate accuracy summary for the pricing catalogue: what "
                    "percentage of models have a confirmed, fresh price, how many are "
                    "currently withheld due to price drift, how many are newly discovered "
                    "and not yet priced, and how many confirmed prices are over 90 days old. "
                    "A single trust signal, distinct from check_price_drift which lists "
                    "individual disputes. Use when the user asks how accurate or trustworthy "
                    "the pricing data is, overall."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            },
            "get_cache_stats": {
                "instance": GetCacheStatsTool(),
                "name": "get_cache_stats",
                "description": (
                    "Report process-lifetime hit/miss counts, total lookups, and hit rate for "
                    "the ~5-minute recommendation cache, separately for the recommend_model tool "
                    "and POST /router/recommend (never combined). Server-operations introspection "
                    "for confirming the cache is reducing recomputation in production, not a "
                    "pricing question. Counts reset on process restart; reading them never "
                    "changes them."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            },
            "record_usage": {
                "instance": RecordUsageTool(aggregator=self.aggregator),
                "name": "record_usage",
                "description": (
                    "Record actual token usage for a completed LLM call. Cost is computed "
                    "server-side from current pricing, never trusted from the caller — this is "
                    "the 'actual spend' counterpart to estimate_cost's hypothetical numbers. "
                    "Usage is attributed to your org. Resubmitting the same request_id for the "
                    "same org is a no-op. Use when the user wants to log or track real LLM spend, "
                    "not just estimate it. "
                    "Requires your service API key on the MCP connection (x-api-key or Authorization: Bearer); "
                    "org_id defaults to, and must match, that key's org."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "model_name": {
                            "type": "string",
                            "description": "Name of the LLM model that was called",
                        },
                        "input_tokens": {
                            "type": "integer",
                            "description": "Number of input tokens actually used",
                            "minimum": 0,
                        },
                        "output_tokens": {
                            "type": "integer",
                            "description": "Number of output tokens actually used",
                            "minimum": 0,
                        },
                        "org_id": {
                            "type": "string",
                            "description": (
                                "Optional organisation ID to attribute this usage to. Defaults to, "
                                "and must match, the org of the service key on the MCP connection"
                            ),
                        },
                        "occurred_at": {
                            "type": "number",
                            "description": "Unix timestamp when the call happened (default: now)",
                        },
                        "request_id": {
                            "type": "string",
                            "description": "Optional idempotency key — resubmitting the same value is a no-op",
                        },
                        "session_id": {
                            "type": "string",
                            "description": (
                                "Optional session ID to tag this event with, so it can later be "
                                "grouped and retrieved via analyze_session_usage — e.g. a bounded "
                                "burst of calls like a coding-agent run or a chat session"
                            ),
                        },
                        "cached_input_tokens": {
                            "type": "integer",
                            "minimum": 0,
                            "description": "How many of input_tokens were reused (cached) input, charged at the lower price",
                        },
                        "effort": {
                            "type": "string",
                            "description": "Effort level the call ran at",
                            "enum": ["low", "medium", "high", "xhigh", "max"],
                        },
                        "task_finished": {
                            "type": "boolean",
                            "description": (
                                "Whether the task this session_id stands for is finished, for "
                                "get_usage_summary's cost per finished task. Send it on the task's last call; the last value sent wins. To mark a task later, send zero tokens"
                            ),
                        },
                    },
                    "required": ["model_name", "input_tokens", "output_tokens"],
                },
            },
            "get_usage_summary": {
                "instance": GetUsageSummaryTool(),
                "name": "get_usage_summary",
                "description": (
                    "Get a summary of actual recorded LLM spend: total cost, request count, and "
                    "breakdowns by model and provider, from usage events previously logged via "
                    "record_usage. Use when the user asks what they've actually spent, as opposed "
                    "to a hypothetical cost estimate. tasks holds the cost per finished task by "
                    "models and effort level, for sessions marked with task_finished. "
                    "Requires your service API key on the MCP connection (x-api-key or Authorization: Bearer); "
                    "org_id defaults to, and must match, that key's org."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "org_id": {
                            "type": "string",
                            "description": (
                                "Optional organisation ID filter. Defaults to, and must match, the "
                                "org of the service key on the MCP connection"
                            ),
                        },
                        "days": {
                            "type": "integer",
                            "description": "Look-back window in days (default: 30, max: 365)",
                            "default": 30,
                            "minimum": 1,
                            "maximum": 365,
                        },
                    },
                    "required": [],
                },
            },
            "analyze_session_usage": {
                "instance": AnalyzeSessionUsageTool(aggregator=self.aggregator),
                "name": "analyze_session_usage",
                "description": (
                    "Analyze one specific session's actual recorded LLM usage (tagged via "
                    "record_usage's session_id) on demand: total input/output tokens, total "
                    "actual cost, and a per-model breakdown if more than one model was used. "
                    "Also runs the session's own observed token pattern through the same "
                    "routing engine behind recommend_model / POST /router/recommend to produce "
                    "a grounded recommendation — or confirm the current choice is already "
                    "optimal — with the estimated dollar savings or increase versus this "
                    "session's actual cost. Returns has_data: false with no recommendation if "
                    "the session_id has no recorded usage. Advisory only — never switches or "
                    "reroutes anything. "
                    "Requires your service API key on the MCP connection (x-api-key or Authorization: Bearer); "
                    "org_id defaults to, and must match, that key's org."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "session_id": {
                            "type": "string",
                            "description": "The session_id previously used when calling record_usage",
                        },
                        "org_id": {
                            "type": "string",
                            "description": (
                                "Optional organisation ID filter — scopes the lookup to usage events "
                                "recorded under that org_id. Defaults to, and must match, the org of "
                                "the service key on the MCP connection"
                            ),
                        },
                    },
                    "required": ["session_id"],
                },
            },
            "import_session_usage": {
                "instance": ImportSessionUsageTool(aggregator=self.aggregator),
                "name": "import_session_usage",
                "description": (
                    "Bulk-import a completed session's usage in a single call — the retroactive "
                    "counterpart to record_usage, for when a session wasn't instrumented live. "
                    "Use when a calling agent (e.g. VS Code Copilot Chat) already has a session's "
                    "turn-by-turn history in its own local store and wants this server to report "
                    "on it exactly as if it had been tracked live. Accepts a list of entries under "
                    "one shared session_id; each entry resolves its input and output tokens "
                    "independently, either from exact counts when known or by estimating from raw "
                    "turn text using this server's existing token counter. Cost is always computed "
                    "server-side from current pricing, never trusted from the caller. A malformed "
                    "entry (no usable tokens/text on one side, or an unresolvable model_name) is "
                    "reported as its own per-entry failure and does not fail the rest of the batch. "
                    "Idempotent like record_usage — resubmitting the same entries (same request_id, "
                    "or the same session_id/model/occurred_at/token-or-text when request_id is "
                    "omitted) is a no-op. Recorded usage is then readable via analyze_session_usage "
                    "and GET /usage/session/{session_id}. "
                    "Requires your service API key on the MCP connection (x-api-key or Authorization: Bearer); "
                    "org_id defaults to, and must match, that key's org. "
                    "POST /mcp request bodies are capped at 1,000,000 bytes (413 above that). "
                    "500 exact-count entries fit comfortably (~150 KB); text-mode imports of long "
                    "sessions can exceed it, so split the entries across several calls under the "
                    "same session_id — imports are idempotent, so overlapping or retried batches "
                    "are safe."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "session_id": {
                            "type": "string",
                            "description": "Shared session ID to tag every entry in this batch with",
                        },
                        "org_id": {
                            "type": "string",
                            "description": (
                                "Optional organisation ID to attribute this usage to. Defaults to, "
                                "and must match, the org of the service key on the MCP connection"
                            ),
                        },
                        "entries": {
                            "type": "array",
                            "description": "Usage entries to import, one per turn/call in the session",
                            "minItems": 1,
                            "maxItems": 500,
                            "items": {
                                "type": "object",
                                "properties": {
                                    "model_name": {
                                        "type": "string",
                                        "description": "Name of the LLM model used for this entry",
                                    },
                                    "occurred_at": {
                                        "type": "number",
                                        "description": "Unix timestamp when this call happened (default: now)",
                                    },
                                    "input_tokens": {
                                        "type": "integer",
                                        "minimum": 0,
                                        "description": "Exact input token count, if known",
                                    },
                                    "output_tokens": {
                                        "type": "integer",
                                        "minimum": 0,
                                        "description": "Exact output token count, if known",
                                    },
                                    "cached_input_tokens": {
                                        "type": "integer",
                                        "minimum": 0,
                                        "description": "How many of input_tokens were reused (cached) input, charged at the lower price",
                                    },
                                    "input_text": {
                                        "type": "string",
                                        "description": (
                                            "Raw input/prompt text — used to estimate input_tokens "
                                            "via this server's token counter when input_tokens isn't known"
                                        ),
                                    },
                                    "output_text": {
                                        "type": "string",
                                        "description": (
                                            "Raw output/response text — used to estimate output_tokens "
                                            "via this server's token counter when output_tokens isn't known"
                                        ),
                                    },
                                    "request_id": {
                                        "type": "string",
                                        "description": (
                                            "Optional idempotency key. When omitted, a deterministic one "
                                            "is derived from session_id/model_name/occurred_at/token-or-text "
                                            "source so resubmitting the same entry is safely a no-op"
                                        ),
                                    },
                                },
                                "required": ["model_name"],
                            },
                        },
                        "effort": {
                            "type": "string",
                            "description": "Effort level the session ran at",
                            "enum": ["low", "medium", "high", "xhigh", "max"],
                        },
                        "task_finished": {
                            "type": "boolean",
                            "description": (
                                "Whether the task this session_id stands for is finished, for "
                                "get_usage_summary's cost per finished task. Omit it when you don't know"
                            ),
                        },
                    },
                    "required": ["session_id", "entries"],
                },
            },
            "register_budget_alert": {
                "instance": RegisterBudgetAlertTool(),
                "name": "register_budget_alert",
                "description": (
                    "Register a webhook URL to receive notifications when actual recorded spend "
                    "(from record_usage) crosses a USD threshold within a rolling window. "
                    "The alert monitors your org's spend. Fires at most once per period_days while "
                    "spend stays over threshold. Returns the alert ID. "
                    "Requires your service API key on the MCP connection (x-api-key or Authorization: Bearer); "
                    "org_id defaults to, and must match, that key's org."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "url": {
                            "type": "string",
                            "description": (
                                "Public https webhook URL to POST when the alert fires "
                                "(no private, internal or loopback hosts; redirects are not followed)"
                            ),
                        },
                        "threshold_usd": {
                            "type": "number",
                            "description": "Spend level in USD that triggers the alert",
                        },
                        "org_id": {
                            "type": "string",
                            "description": (
                                "Organisation to monitor. Defaults to, and must match, the org of the "
                                "service key on the MCP connection"
                            ),
                        },
                        "period_days": {
                            "type": "integer",
                            "description": "Rolling look-back window for the spend check, in days (default: 30)",
                            "default": 30,
                        },
                    },
                    "required": ["url", "threshold_usd"],
                },
            },
            "list_budget_alerts": {
                "instance": ListBudgetAlertsTool(),
                "name": "list_budget_alerts",
                "description": (
                    "List your org's registered budget-spend webhook alerts with their IDs and "
                    "settings. Requires your service API key on the MCP connection (x-api-key or "
                    "Authorization: Bearer); only alerts for that key's org are returned."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {},
                    "required": [],
                },
            },
            "delete_budget_alert": {
                "instance": DeleteBudgetAlertTool(),
                "name": "delete_budget_alert",
                "description": (
                    "Delete one of your org's registered budget-spend alerts by its ID. Requires "
                    "your service API key on the MCP connection (x-api-key or Authorization: "
                    "Bearer); another org's alert ID reads as not found."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "alert_id": {
                            "type": "integer",
                            "description": "The ID of the alert to delete (from list_budget_alerts or register_budget_alert)",
                        },
                    },
                    "required": ["alert_id"],
                },
            },
            "dispatch": {
                "instance": DispatchTool(),
                "name": "dispatch",
                "description": (
                    "Send a text chat request through the dispatch gateway: it applies your policy, "
                    "runs the best eligible model, and returns the completion, usage and the full "
                    "dispatch_receipt (chosen model, reason, cost, savings, attempts) — the same as "
                    "POST /v1/chat/completions with a `dispatch` object. This makes a REAL model call "
                    "billed to your own provider keys stored for your org (POST /dispatch/keys), and the "
                    "spend is recorded against your org. Requires your service API key on the MCP "
                    "connection (x-api-key or Authorization: Bearer); the operator key and anonymous "
                    "callers get dispatch_requires_api_key, and the local STDIO server refuses with "
                    "dispatch_requires_hosted_mcp. Pass prompt (with optional system) or messages, not "
                    "both. Text-only, single-choice, non-streaming; no tools/functions. Refusals carry "
                    "the same error codes as HTTP. Calls can take a while with failover: bound them with "
                    "dispatch.failover.timeout_ms and dispatch.failover.max_attempts, and set "
                    "LLM_PRICING_MCP_TIMEOUT_MS=120000 when using the npx bridge."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "prompt": {
                            "type": "string",
                            "description": "The user prompt (use this or messages, not both)",
                        },
                        "system": {
                            "type": "string",
                            "description": "Optional system prompt, only with prompt",
                        },
                        "messages": {
                            "type": "array",
                            "minItems": 1,
                            "description": "OpenAI-style chat messages (use this or prompt, not both)",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "role": {"type": "string", "enum": ["system", "user", "assistant"]},
                                    "content": {"type": "string"},
                                },
                                "required": ["role", "content"],
                            },
                        },
                        "model": {
                            "type": "string",
                            "description": "Requested model name (default 'auto'); the policy decides what runs",
                        },
                        "max_tokens": {
                            "type": "integer",
                            "minimum": 1,
                            "description": "Max completion tokens (server default when omitted)",
                        },
                        "temperature": {"type": "number", "description": "Sampling temperature"},
                        "top_p": {"type": "number", "description": "Nucleus sampling"},
                        "stop": {
                            "description": "Stop sequence or list of stop sequences",
                            "anyOf": [
                                {"type": "string"},
                                {"type": "array", "items": {"type": "string"}},
                            ],
                        },
                        "dispatch": _DISPATCH_POLICY_SCHEMA,
                    },
                    "required": [],
                },
            },
            "ask_agent": {
                "instance": AskAgentTool(),
                "name": "ask_agent",
                "description": (
                    "Ask the LLM Pricing AI agent a question in natural language. "
                    "Use for complex queries about pricing, model recommendations, "
                    "cost optimisation advice, or anything that benefits from multi-step reasoning. "
                    "No key needed; with a service key on the connection the chat is linked to that account."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "message": {
                            "type": "string",
                            "description": "The question or task for the pricing agent",
                        },
                        "conversation_id": {
                            "type": "string",
                            "description": "Optional conversation ID to continue a previous session",
                        },
                        "autonomous": {
                            "type": "boolean",
                            "description": "Run in autonomous task mode (default: false)",
                            "default": False,
                        },
                    },
                    "required": ["message"],
                },
            },
            "support_chat": {
                "instance": SupportChatTool(),
                "name": "support_chat",
                "description": (
                    "Ask the customer support assistant about THIS service: plans and prices, signing up, "
                    "upgrading or cancelling, invoices, service API keys (rotation, lost key), rate limits, "
                    "connecting over MCP or REST, data accuracy, and how to reach the owner. Answers come "
                    "only from the published FAQ, the plan catalogue and the caller's own account; anything "
                    "the assistant cannot do (refunds, credits, disputes, lost key without the current key, "
                    "'talk to a human', security reports) is escalated to the owner with a reference. "
                    "Identity-aware: with your service key on the MCP connection (x-api-key or Authorization: "
                    "Bearer) it can describe your own plan, payment status, rate limit and key preview; without "
                    "a key it answers in general. It never reveals keys or other customers' data, never changes "
                    "billing, and is capped per caller per day (a cap hit returns a non-LLM fallback with FAQ "
                    "links). The local STDIO server refuses with support_requires_hosted_mcp."
                ),
                "input_schema": {
                    "type": "object",
                    "properties": {
                        "message": {
                            "type": "string",
                            "description": "Your support question (max 10,000 characters)",
                        },
                        "conversation_id": {
                            "type": "string",
                            "description": "Optional conversation_id from an earlier support_chat reply",
                        },
                    },
                    "required": ["message"],
                },
            },
        }

    def set_agent(self, tool_name: str, agent) -> None:
        """Late-bind an agent into an agent-backed tool (agents initialize after tool setup)."""
        instance = self.tools.get(tool_name, {}).get("instance")
        if instance is None or not hasattr(instance, "set_agent"):
            raise KeyError(f"no agent-backed tool named {tool_name!r}")
        instance.set_agent(agent)

    def agent_bound(self, tool_name: str) -> bool:
        """True when the agent-backed tool already has its agent."""
        instance = self.tools.get(tool_name, {}).get("instance")
        return getattr(instance, "_agent", None) is not None

    def set_pricing_agent(self, agent) -> None:
        self.set_agent("ask_agent", agent)

    def set_support_agent(self, agent) -> None:
        self.set_agent("support_chat", agent)

    def get_tool(self, name: str) -> Dict[str, Any]:
        """Get tool metadata by name."""
        return self.tools.get(name)

    def short_list_instructions(self) -> str:
        """What a short-list connection tells the assistant at ``initialize`` (v1.108.0)."""
        return (
            f"This connection lists {len(SHORT_LIST_TOOLS)} of this server's {len(self.tools)} tools: the ones for "
            "choosing a model and working out its cost. The others cover price history and alerts, usage and "
            "budgets, data checks, support, and dispatch. If the user needs one of those, tell them they can list "
            "every tool by removing tools=short from this server's address (or LLM_PRICING_TOOLS=short from its "
            "settings) and reconnecting."
        )

    def list_tools(self, short: bool = False):
        """List the available tools with their metadata: all of them, or SHORT_LIST_TOOLS (v1.108.0)."""
        tools = [self.tools[name] for name in SHORT_LIST_TOOLS] if short else self.tools.values()
        return [
            {
                "name": tool["name"],
                **label_fields(tool["name"]),
                "description": tool["description"],
                "inputSchema": tool["input_schema"],
            }
            for tool in tools
        ]

    def caller_access(self, name: str) -> str:
        """Access level a tool declares via its ``caller_access`` attribute (PUBLIC if absent).

        Unknown tool names are PUBLIC so callers never resolve an identity for them.
        """
        tool = self.tools.get(name)
        if not tool:
            return PUBLIC
        return getattr(tool["instance"], "caller_access", PUBLIC)

    async def execute_tool(
        self,
        name: str,
        arguments: Dict[str, Any],
        caller: McpCaller = ANONYMOUS,
    ) -> Dict[str, Any]:
        """Execute a tool by name with given arguments.

        ``caller`` (v1.79.1) is who is calling. It defaults to ANONYMOUS, so every
        existing two-argument caller (STDIO, the PricingAgent) is anonymous. PUBLIC
        tools never see the caller and behave exactly as before; non-public tools are
        authorised first, and a refusal comes back as a normal ``success: false``
        tool result rather than an exception.
        """
        tool = self.tools.get(name)
        if not tool:
            return {
                "success": False,
                "error": f"Tool '{name}' not found",
            }

        instance = tool["instance"]
        try:
            access = self.caller_access(name)
            if access == PUBLIC:
                return await instance.execute(arguments)
            # v1.80.0: a tool that needs a connection credential refuses on STDIO with guidance.
            # v1.84.0: IDENTITY_AWARE tools (support_chat) refuse there too — no identity to be aware of.
            if self.transport == TRANSPORT_STDIO and hasattr(instance, "stdio_refusal"):
                return instance.stdio_refusal()
            refusal = authorize(caller, access, arguments)
            if refusal is not None:
                # A tool may replace the generic customer_key_required with its own refusal
                # (dispatch: HTTP's dispatch_requires_api_key). org_mismatch passes through.
                if refusal.get("error_code") == "customer_key_required" and hasattr(instance, "access_refusal"):
                    return instance.access_refusal()
                return refusal
            result = await instance.execute(arguments, caller=caller)
            return result
        except Exception as e:
            if getattr(instance, "redact_errors", False):
                return {
                    "success": False,
                    "error": f"Failed to execute tool '{name}'",
                    "error_type": type(e).__name__,
                }
            return {
                "success": False,
                "error": f"Failed to execute tool '{name}': {str(e)}",
                "error_type": type(e).__name__,
            }
