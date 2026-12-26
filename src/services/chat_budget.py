"""Daily spending limits for the pricing chat (v1.105.0).

The pricing chat runs on the operator's own LLM key, and anyone may ask without a key: on the
website, over ``POST /agent/chat``, with the ``ask_agent`` MCP tool and with the npm package's ``ask``
command. A limit per minute does not bound what a day costs, so two daily limits do:

- one for each caller (a customer's account, else the client address, held in memory only), and
- one for everybody together, which is the most the chat can cost in a day.

The spend is written to the orchestrator ledger, so the total holds across worker processes and
restarts and shows in the owner's budget. Without a ledger the total is kept in this process. The
caller's own counter is always per process (Fly runs two), so a caller can reach twice their limit but
never more than the total. Every running question holds ``HOLD_USD`` until its real cost is known, or a
burst of questions sent together would all pass before the first one is counted.
"""
import asyncio
import logging
import time
from collections import defaultdict
from typing import Any, Dict, Optional

from src.services.support_budget import caller_key, next_utc_midnight_iso, price_turn, utc_day

logger = logging.getLogger(__name__)

CHAT_SPEND_WORKFLOW = "pricing_chat"
CHAT_SPEND_AGENT = "pricing_agent"
HOLD_USD = 0.05


class ChatLimitReached(Exception):
    """Today's allowance is used. The text is meant for the person asking."""

    def __init__(self, reset_at: str) -> None:
        self.reset_at = reset_at
        super().__init__(
            f"The chat has used today's allowance. It starts again at {reset_at}. "
            "Prices and comparisons still work without it: see /compare and /calculator."
        )


class ChatBudget:
    """What the pricing chat has cost today, by caller and in total."""

    def __init__(self, settings: Any, clock=time.time) -> None:
        self._settings = settings
        self._clock = clock
        self._lock = asyncio.Lock()
        self._day = utc_day(clock())
        self._spent: Dict[str, float] = defaultdict(float)
        self._held: Dict[str, float] = defaultdict(float)

    def _today(self) -> str:
        day = utc_day(self._clock())
        if day != self._day:
            self._day = day
            self._spent.clear()
        return day

    async def start(self, caller: Any, address: Optional[str] = None) -> str:
        """Hold a place for one question. Raises ChatLimitReached when a limit is used up.

        Every key this returns must be passed to ``finish``, also when the question fails.
        """
        key = caller_key(caller, address)
        ledger = await self._ledger_total()
        async with self._lock:
            self._today()
            total = max(ledger, sum(self._spent.values())) + sum(self._held.values())
            # Without a connection (the local STDIO server) there is one caller, on their own LLM key
            no_caller_limit = key.startswith("ip:") and not address
            mine = self._spent[key] + self._held[key]
            if total >= self._settings.agent_daily_cap_usd or (
                    not no_caller_limit and mine >= self._settings.agent_daily_cap_per_caller_usd):
                logger.warning("pricing chat: daily limit reached (total %.2f USD)", total)
                raise ChatLimitReached(next_utc_midnight_iso(self._clock()))
            self._held[key] += HOLD_USD
        return key

    async def finish(self, key: str, usage: Dict[str, int], abandoned: bool = False) -> float:
        """Replace the hold with what the question cost. Returns that cost.

        An ``abandoned`` question counts as the hold at least: the LLM call it broke off is paid for,
        and nobody told us what it used.
        """
        tokens_in, tokens_out = int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
        cost = 0.0
        try:
            if tokens_in or tokens_out:
                cost = await price_turn(self._settings, tokens_in, tokens_out)
            if abandoned:
                cost = max(cost, HOLD_USD)
        finally:
            async with self._lock:
                self._today()
                self._spent[key] += cost
                self._held[key] -= HOLD_USD
                if self._held[key] < HOLD_USD / 2:
                    del self._held[key]
        if cost:
            await self._write(tokens_in, tokens_out, cost)
        return cost

    async def _ledger_total(self) -> float:
        from src.services.orchestrator_service import get_orchestrator_service
        try:
            store = get_orchestrator_service().store
            return await store.spend_total(workflow_id=CHAT_SPEND_WORKFLOW, run_id=self._ledger_day())
        except RuntimeError:
            return 0.0  # no ledger on this server: this process's own count applies
        except Exception as exc:
            logger.warning("pricing chat: spend ledger not readable: %s", type(exc).__name__)
            return 0.0

    async def _write(self, tokens_in: int, tokens_out: int, cost: float) -> None:
        from src.services.orchestrator_service import get_orchestrator_service
        try:
            await get_orchestrator_service().record_agent_spend(
                CHAT_SPEND_WORKFLOW, CHAT_SPEND_AGENT, self._ledger_day(), self._settings.agent_model,
                tokens_in, tokens_out, cost)
        except RuntimeError:
            return
        except Exception as exc:  # the counters in this process already took the cost
            logger.warning("pricing chat: spend ledger write failed: %s", type(exc).__name__)

    def _ledger_day(self) -> str:
        return f"day:{utc_day(self._clock())}"


_budget: Optional[ChatBudget] = None


def get_chat_budget(settings: Any) -> ChatBudget:
    """Process-wide counters (created on first use with the given settings)."""
    global _budget
    if _budget is None:
        _budget = ChatBudget(settings)
    return _budget


def reset_chat_budget() -> None:
    """Tests only."""
    global _budget
    _budget = None
