"""MCP Tool: Register a price-change alert webhook."""
from typing import Any, Dict, Optional

from mcp.caller import IDENTITY_AWARE, McpCaller
from src.services.pricing_alerts import get_pricing_alert_service
from src.services.webhook_guard import WebhookURLRejected


class RegisterPriceAlertTool:
    """Register a webhook URL to be called when a model's price changes beyond a threshold.

    Anyone may register one. With a customer's key on the connection the alert is linked to that account
    (v1.99.5), so the account's export and deletion cover it.
    """

    caller_access = IDENTITY_AWARE

    async def execute(self, arguments: Dict[str, Any], caller: Optional[McpCaller] = None) -> Dict[str, Any]:
        url: Optional[str] = arguments.get("url")
        if not url:
            return {"success": False, "error": "url is required"}

        threshold_pct: float = float(arguments.get("threshold_pct", 5.0))
        if threshold_pct <= 0:
            return {"success": False, "error": "threshold_pct must be greater than 0"}

        provider: Optional[str] = arguments.get("provider") or None
        model_name: Optional[str] = arguments.get("model_name") or None

        try:
            svc = get_pricing_alert_service()
        except RuntimeError as exc:
            return {"success": False, "error": str(exc)}

        try:
            record = await svc.register(
                url=url,
                threshold_pct=threshold_pct,
                provider=provider,
                model_name=model_name,
                **({"org_id": caller.org_id} if caller is not None and caller.is_customer else {}),
            )
            return {"success": True, **record}
        except WebhookURLRejected as exc:
            # v1.80.1: fixed, non-revealing message; nothing was stored.
            return {
                "success": False,
                "error": exc.message,
                "error_code": "invalid_webhook_url",
                "reason": exc.reason,
            }
        except Exception as exc:
            return {"success": False, "error": str(exc), "error_type": type(exc).__name__}
