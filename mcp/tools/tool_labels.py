"""A plain title and a safety label for every MCP tool.

``tools/list`` sends these with each tool, so an assistant can show a readable name and knows
which calls only look something up. Claude's connector directory requires both. Each label
follows the tool's code, not its name:

- READS: changes nothing that is stored and sends nothing out.
- ADDS: stores something new, or opens a request; it cannot change or delete what is there.
- ASK_FIRST: can delete something, or spends the caller's money. Assistants should always ask.

Counting calls in memory and refreshing the price cache are not changes in this sense.
tests/test_tool_labels.py runs every READS tool and checks that the databases stay the same.
"""
from typing import Any, Dict, Tuple

READS = {"readOnlyHint": True, "destructiveHint": False}
ADDS = {"readOnlyHint": False, "destructiveHint": False}
ASK_FIRST = {"readOnlyHint": False, "destructiveHint": True}

TOOL_LABELS: Dict[str, Tuple[str, Dict[str, bool]]] = {
    # Choosing a model and working out its cost
    "recommend_model": ("Recommend a model", READS),
    "compare_costs": ("Compare model costs", READS),
    "estimate_cost": ("Estimate a model's cost", READS),
    "predict_cost": ("Predict a prompt's cost", READS),
    "optimize_workload": ("Plan models for several tasks", READS),
    "get_all_pricing": ("List model prices", READS),
    "get_pricing_trends": ("See recent price changes", READS),
    "get_ide_pricing": ("Compare coding tool plans", READS),
    # More about models and prices
    "get_performance_metrics": ("Compare speed and context size", READS),
    "get_use_cases": ("See what each model is good at", READS),
    "get_pricing_history": ("Look up past prices", READS),
    "get_pricing_export_url": ("Get a price history download link", READS),
    "check_price_drift": ("Check prices against a reference", READS),
    "get_data_quality": ("See how accurate the prices are", READS),
    # Price alerts
    "register_price_alert": ("Set a price alert", ADDS),
    "manage_price_alert": ("View or delete your price alert", ASK_FIRST),
    # Your own usage and budgets
    "record_usage": ("Record token usage", ADDS),
    "import_session_usage": ("Import a session's usage", ADDS),
    "get_usage_summary": ("Summarize your spending", READS),
    "analyze_session_usage": ("Review one session's cost", READS),
    "register_budget_alert": ("Set a budget alert", ADDS),
    "list_budget_alerts": ("List your budget alerts", READS),
    "delete_budget_alert": ("Delete a budget alert", ASK_FIRST),
    # A paid model call on the caller's own provider account
    "dispatch": ("Run a request on the best model", ASK_FIRST),
    # Assistants. Both store the chat. The pricing one can also delete an alert when it is given
    # the alert_token (it has manage_price_alert); the support one can only open a request.
    "ask_agent": ("Ask the pricing assistant", ASK_FIRST),
    "support_chat": ("Ask customer support", ADDS),
    # For whoever runs the server
    "get_telemetry": ("Server usage statistics", READS),
    "get_cache_stats": ("Recommendation cache statistics", READS),
    "list_price_alerts": ("List all price alerts (operator)", READS),
    "delete_price_alert": ("Delete any price alert (operator)", ASK_FIRST),
    "list_conversations": ("List stored chats (operator)", READS),
    "delete_conversation": ("Delete a stored chat (operator)", ASK_FIRST),
}


def label_fields(name: str) -> Dict[str, Any]:
    """The ``title`` and ``annotations`` of one tool, as ``tools/list`` sends them.

    The title is in both places: newer clients read the first, older ones the second.
    """
    title, hints = TOOL_LABELS[name]
    return {"title": title, "annotations": {"title": title, **hints}}
