"""Makes the server, not the AI model, do the sum for a cost a day, a month or a year (v1.122.0).

Asked what sorting 10,000 emails a day costs a month, the AI model once gave the cost of a day as the cost
of a month. ``estimate_cost`` and ``compare_costs`` do that sum themselves when they get ``requests`` and
``per``. The prompt tells the AI model to pass them. When it answered without, it is asked once more, and
when the server's figures are still not in the reply, they are added at the end.

The words are English. For other languages only the prompt helps.
"""
import re
from typing import Any, Dict, List, Optional

_PERIOD = r"(?:second|minute|hour|day|week|month|quarter|year)"
# "10,000 emails a day", "500 requests/hour", "2k calls per week", "20,000 daily". Not "$20 a month": that is a price
_VOLUME = re.compile(
    r"(?<![$€£₹\w.,\-])\d[\d,.]*\s?(?:k|m|thousand|million|billion)?\b(?:\W+(?!costs?\b|pric)[a-z][\w\-]*){0,5}?"
    rf"(?:\s*/\s*{_PERIOD}|\s+(?:a|an|per|each|every)\s+{_PERIOD}|\s+(?:hourly|daily|weekly|monthly|yearly|annually))\b", re.I)
_COST = re.compile(
    r"[$€£₹]|\b(?:costs?|costing|prices?|priced|pricing|pay|paying|spend|spending|bill|budget|how much|cheap\w*|expensive|afford)\b", re.I)
_MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d+)?)")
_NAMED = {"per_month": re.compile(r"\bmonth", re.I), "per_year": re.compile(r"\b(?:year|annual)", re.I)}
_TOOLS = ("estimate_cost", "compare_costs")

DO_THE_SUM = (
    "The question gives an amount of work in each period. Don't work out a cost a day, a month or a year yourself. Call "
    "estimate_cost, or compare_costs for several models, with the tokens of ONE request, `requests` and `per`. If the user "
    "gave no token counts, assume some and say so. Then answer the question again and copy the figures from the result."
)
SERVER_SUM = "The server worked these figures out, so go by them:"
CHECK_IT = (
    "Please check that total: the AI model worked it out by itself. The calculator at /calculator works out a cost from your "
    "own numbers."
)


def _asked(question: str, reply: str) -> bool:
    """Whether the question gives an amount of work in each period and the reply answers it with a sum of money."""
    return bool(_VOLUME.search(question) and _COST.search(question) and _MONEY.search(reply))


def _sums(tool_calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """The results in which the server did the sum."""
    return [c["result"] for c in tool_calls
            if c.get("tool") in _TOOLS and isinstance(c.get("result"), dict) and c["result"].get("over_time")]


def ask_again(question: str, reply: str, tool_calls: List[Dict[str, Any]]) -> Optional[str]:
    """What to tell the AI model before its reply is used, or None when the reply can stay."""
    return DO_THE_SUM if _asked(question, reply) and not _sums(tool_calls) else None


def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _says(reply: str, question: str, rows: List[Dict[str, Any]]) -> bool:
    """Whether the reply has the server's figures for the periods asked about, for each model that it names."""
    amounts = [float(m.replace(",", "")) for m in _MONEY.findall(reply)]
    periods = [p for p, word in _NAMED.items() if word.search(question)] or ["per_month"]
    named = [r for r in rows if _plain(r["model_name"]) in _plain(reply)]
    return bool(named) and all(
        any(abs(a - r[p]) <= max(0.02 * r[p], 0.005) for a in amounts) for r in named for p in periods)


def with_server_sum(question: str, reply: str, tool_calls: List[Dict[str, Any]]) -> str:
    """The reply, with the server's figures at its end when they are missing there."""
    sums = _sums(tool_calls)
    if not sums:
        return f"{reply.rstrip()}\n\n{CHECK_IT}" if _asked(question, reply) else reply
    if not reply or any(_says(reply, question, s["over_time"]["costs"]) for s in sums):
        return reply
    return f"{reply.rstrip()}\n\n{SERVER_SUM}\n{sums[-1]['answer']}"
