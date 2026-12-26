"""MCP Server implementation with JSON-RPC 2.0 over STDIO."""
import sys
import json
import logging
import asyncio
import time
from typing import Any, Dict, Optional
from pathlib import Path

# Add src to path for imports
sys.path.insert(0, str(Path(__file__).parent.parent))

from mcp.tools._client import handshake_client  # noqa: E402
from mcp.tools.tool_manager import TRANSPORT_STDIO, ToolManager, wants_short_list  # noqa: E402
from src import __version__  # noqa: E402
from src.services.pricing_aggregator import PricingAggregatorService, get_pricing_aggregator  # noqa: E402
from src.services.telemetry import get_telemetry_service  # noqa: E402

# Configure logging - disabled for MCP stdio mode to avoid interference
logging.basicConfig(
    level=logging.CRITICAL,  # Only log critical errors
    format='%(asctime)s - %(name)s - %(levelname)s - %(message)s',
    handlers=[logging.NullHandler()]  # Don't write logs to avoid file permission issues
)
logger = logging.getLogger(__name__)


class MCPServer:
    """Model Context Protocol Server with JSON-RPC 2.0 over STDIO."""

    def __init__(self, aggregator: Optional[PricingAggregatorService] = None, short_list: bool = False):
        """Initialize the MCP server.

        Args:
            aggregator: Shared PricingAggregatorService instance forwarded to
                every tool via ToolManager, so all MCP tools in this STDIO
                process share one pricing cache/TTL with each other instead
                of each constructing its own. Defaults to None (each tool
                builds its own instance), preserving prior behavior for
                direct no-arg construction (e.g. in tests).
            short_list: List only the short set of tools (v1.108.0, LLM_PRICING_TOOLS=short).
                The others still run when called by name.

        The ToolManager is built with transport='stdio' (v1.80.0), so tools that need a
        connection credential (dispatch) return a structured hosted-only refusal here.
        """
        self.version = __version__
        self.name = "LLM Pricing MCP Server"
        self.tool_manager = ToolManager(aggregator=aggregator, transport=TRANSPORT_STDIO)
        self.short_list = short_list
        self.telemetry = get_telemetry_service()
        self.request_id_counter = 0
        # v1.85.0: clientInfo.name from `initialize` (the STDIO process serves one client)
        self._client_name: Optional[str] = None
        logger.info(f"Initializing {self.name} v{self.version}")

    async def run(self):
        """Run the MCP server in STDIO mode."""
        logger.info("MCP Server starting (STDIO mode)")

        try:
            while True:
                # Read a line from stdin (synchronous, more reliable on Windows)
                try:
                    line = sys.stdin.readline()
                    if not line:
                        logger.info("EOF reached, shutting down")
                        break

                    line = line.strip()
                    if not line:
                        continue

                    # Parse JSON-RPC request
                    request = json.loads(line)
                    # Method and id only (v1.79.1): request bodies can carry tool
                    # arguments and must never be logged in full.
                    logger.debug(
                        "Received request: method=%s id=%s",
                        request.get("method") if isinstance(request, dict) else None,
                        request.get("id") if isinstance(request, dict) else None,
                    )

                    # Track timing
                    start_time = time.time()

                    # Handle the request
                    response = await self._handle_request(request)

                    # Track telemetry
                    response_time_ms = (time.time() - start_time) * 1000
                    method = request.get("method", "unknown")
                    # Don't treat notifications (no response) as errors
                    is_notification = response is None
                    status_code = 200 if (response and "error" not in response) or is_notification else 500

                    self.telemetry.track_endpoint_request(
                        path=f"mcp:{method}",
                        method="MCP",
                        response_time_ms=response_time_ms,
                        status_code=status_code,
                        client_ip="mcp_client"
                    )

                    # Track tool usage specifically
                    if method == "tools/call" and "params" in request:
                        tool_name = request["params"].get("name", "unknown")
                        self.telemetry.track_feature_usage(f"mcp_tool:{tool_name}")

                    # Send response (skip for notifications)
                    if response is not None:
                        logger.debug("Sending response: id=%s", response.get("id"))
                        print(json.dumps(response), flush=True)

                except json.JSONDecodeError as e:
                    logger.error(f"Invalid JSON: {e}")
                    print(json.dumps(self._error_response(
                        None,
                        -32700,
                        "Parse error"
                    )), flush=True)
                except Exception as e:
                    logger.error(f"Error processing request: {e}", exc_info=True)
                    print(json.dumps(self._error_response(
                        None,
                        -32603,
                        "Internal error"
                    )), flush=True)

        except KeyboardInterrupt:
            logger.info("Keyboard interrupt received")
        except Exception as e:
            logger.error(f"Server error: {e}", exc_info=True)

    async def _handle_request(self, request: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Handle a JSON-RPC 2.0 request. Returns None for notifications."""
        # Validate JSON-RPC 2.0 structure
        if "jsonrpc" not in request or request["jsonrpc"] != "2.0":
            return self._error_response(
                request.get("id"),
                -32600,
                "Invalid Request: jsonrpc must be '2.0'"
            )

        if "method" not in request:
            return self._error_response(
                request.get("id"),
                -32600,
                "Invalid Request: method is required"
            )

        method = request["method"]
        request_id = request.get("id")
        params = request.get("params", {})

        logger.info(f"Handling method: {method}")

        # Handle different methods
        if method == "initialize":
            client_info = params.get("clientInfo") if isinstance(params, dict) else None
            name = client_info.get("name") if isinstance(client_info, dict) else None
            self._client_name = name[:100] if isinstance(name, str) and name else None
            return self._success_response(request_id, self._get_initialization_response())

        elif method == "initialized":
            # Notification with no response required
            logger.info("Client initialized notification received")
            return None

        elif method == "notifications/initialized":
            # Alternative form of initialized notification
            logger.info("Client initialized notification received")
            return None

        elif method == "tools/list":
            return self._success_response(request_id, {
                "tools": self.tool_manager.list_tools(short=self.short_list)
            })

        elif method == "tools/call":
            if not isinstance(params, dict) or "name" not in params:
                return self._error_response(
                    request_id,
                    -32602,
                    "Invalid params: name is required"
                )

            tool_name = params["name"]
            tool_arguments = params.get("arguments", {})

            # STDIO never resolves a caller (v1.79.1): it is always anonymous, so
            # org-scoped tools refuse with customer_key_required, the four
            # operator-only tools (v1.79.2) with operator_key_required, and dispatch
            # (v1.80.0) with dispatch_requires_hosted_mcp.
            token = handshake_client.set(self._client_name)
            try:
                result = await self.tool_manager.execute_tool(tool_name, tool_arguments)
            finally:
                handshake_client.reset(token)

            # Wrap result in MCP content format
            mcp_result = {
                "content": [
                    {
                        "type": "text",
                        "text": json.dumps(result, indent=2)
                    }
                ]
            }
            return self._success_response(request_id, mcp_result)

        else:
            return self._error_response(
                request_id,
                -32601,
                f"Method not found: {method}"
            )

    def _get_initialization_response(self) -> Dict[str, Any]:
        """Get server initialization response."""
        response = {
            "protocolVersion": "2024-11-05",
            "capabilities": {
                "tools": {}
            },
            "serverInfo": {
                "name": self.name,
                "version": self.version
            }
        }
        if self.short_list:
            response["instructions"] = self.tool_manager.short_list_instructions()
        return response

    def _success_response(
        self,
        request_id: Optional[str],
        result: Any
    ) -> Dict[str, Any]:
        """Create a successful JSON-RPC 2.0 response."""
        response = {
            "jsonrpc": "2.0",
            "result": result
        }
        if request_id is not None:
            response["id"] = request_id
        return response

    def _error_response(
        self,
        request_id: Optional[str],
        code: int,
        message: str,
        data: Optional[Any] = None
    ) -> Dict[str, Any]:
        """Create a JSON-RPC 2.0 error response."""
        error = {
            "code": code,
            "message": message
        }
        if data is not None:
            error["data"] = data

        response = {
            "jsonrpc": "2.0",
            "error": error
        }
        if request_id is not None:
            response["id"] = request_id
        return response


async def main():
    """Main entry point for the MCP server."""
    import os
    from src.services.pricing_history import init_pricing_history_service
    from src.services.pricing_alerts import init_pricing_alert_service
    from agent.conversation import init_conversation_store

    # Initialize services that require async setup
    db_path = os.environ.get("PRICING_HISTORY_DB_PATH", "pricing_history.db")
    await init_pricing_history_service(db_path)
    await init_pricing_alert_service(db_path)

    # v1.80.1: loud warning when the local-dev webhook opt-out is on. STDIO logging is
    # silenced above (stdout carries the protocol), so also echo it to stderr.
    from src.services.webhook_guard import _PRIVATE_WARNING, warn_if_private_targets_allowed
    if warn_if_private_targets_allowed(logger):
        print(f"WARNING: {_PRIVATE_WARNING}", file=sys.stderr)

    await init_conversation_store(
        db_path=os.environ.get("CONVERSATION_DB_PATH", None),
        max_turns=50,
    )

    # Resolve the process-wide pricing aggregator singleton once so every MCP
    # tool call in this STDIO process shares one warm pricing cache instead of
    # each tool constructing (and re-fetching with) its own.
    aggregator = await get_pricing_aggregator()
    server = MCPServer(
        aggregator=aggregator,
        short_list=wants_short_list(os.environ.get("LLM_PRICING_TOOLS")),
    )

    # Wire PricingAgent into ask_agent tool (requires API key)
    try:
        from agent.pricing_agent import PricingAgent
        agent = PricingAgent()
        ask_tool = server.tool_manager.tools.get("ask_agent", {}).get("instance")
        if ask_tool is not None:
            ask_tool.set_agent(agent)
    except Exception:
        pass  # nosec B110 — agent unavailable without API key config

    await server.run()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except Exception as e:
        logger.error(f"Fatal error: {e}", exc_info=True)
        sys.exit(1)
