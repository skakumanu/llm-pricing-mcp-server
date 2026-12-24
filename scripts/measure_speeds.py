#!/usr/bin/env python3
"""Time real requests and write ``data/speed_measurements.json``. THIS SPENDS MONEY with ``--run``.

    python scripts/measure_speeds.py          # print the plan and its cost; sends nothing
    python scripts/measure_speeds.py --run    # send the requests (normally only the workflow does)

``--run`` sends nothing unless both of these are set, and nothing else in this repository sets them:

* ``SPEED_TEST_MONTHLY_LIMIT_USD``: a number above 0 and at most ``MAX_MONTHLY_LIMIT_USD``.
* ``SPEED_TEST_<PROVIDER>_API_KEY`` (for example ``SPEED_TEST_OPENAI_API_KEY``): only providers with
  one are tested. The server's own keys have other names and are never read.

How the limit holds. A month allows ``RUNS_PER_MONTH`` runs, and each may spend an equal share of the
limit. Before each request its highest possible cost (every allowed output token, and one input token
per character sent) is set aside, and the request is skipped when that does not fit in what is left.
Afterwards the cost of the tokens the provider reports replaces it; a request that failed without a
report keeps the full amount. The one thing this can't stop is a provider billing past the output
limit it was given, so set a spending limit with each provider too.

Tests go round by round, cheapest model first, so a small limit means fewer tests for each model
rather than none for the last ones. A model needs ``MIN_TESTS`` good tests, otherwise its earlier
measurement stays until it is too old to serve.
"""
import argparse
import asyncio
import json
import math
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from pathlib import Path
from statistics import median
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.models.pricing import PricingMetrics  # noqa: E402
from src.services.dispatch_executors import (  # noqa: E402
    EVENT_DELTA, EVENT_USAGE, EXECUTABLE_PROVIDERS, OUTCOME_SERVER_ERROR, OUTCOME_TIMEOUT, ChatRequest,
    ExecutorError, get_executor,
)
from src.services.model_access import is_restricted  # noqa: E402
from src.services.speed_measurements import DEFAULT_SPEEDS_PATH, MIN_TESTS, is_current  # noqa: E402

LIMIT_ENV = "SPEED_TEST_MONTHLY_LIMIT_USD"
MAX_MONTHLY_LIMIT_USD = 10.0
RUNS_PER_MONTH = 5  # no weekday falls more often than this in a month
TESTS_PER_MODEL = 5
MAX_FAILURES = 2
MAX_OUTPUT_TOKENS = 1500  # a reasoning model's thinking counts too
TIMEOUT_S = 60.0
PROMPT = "In about 200 words, explain how a refrigerator keeps food cold."
OVERHEAD_TOKENS = 50  # what a provider may add around the prompt

# The models worth timing, by the provider's own name. Add a new release here by hand: each one costs.
MODELS: Dict[str, Tuple[str, ...]] = {
    "Anthropic": ("claude-opus-5-6", "claude-fable-5-2", "claude-sonnet-5-6", "claude-haiku-5-5"),
    "OpenAI": ("gpt-6.3-astra", "gpt-6.2-sol", "gpt-6.1-terra", "gpt-6-luna", "gpt-5.5", "gpt-4.1-mini"),
    "Google": ("gemini-4-carbon", "gemini-4-neon", "gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash-lite"),
    "DeepSeek": ("deepseek-v4-pro", "deepseek-flash"),
    "Mistral AI": ("mistral-medium-latest", "mistral-small-latest"),
    "xAI": ("grok-3",),
}


class NotAllowed(Exception):
    """A reason to send nothing at all."""


def key_env(provider: str) -> str:
    return f"SPEED_TEST_{EXECUTABLE_PROVIDERS[provider].slug.upper()}_API_KEY"


def run_budget(env: Mapping[str, str], runs_this_month: int) -> float:
    """What this run may spend, or NotAllowed. ``runs_this_month`` counts this run."""
    raw = (env.get(LIMIT_ENV) or "").strip()
    try:
        limit = float(raw or 0)
    except ValueError:
        raise NotAllowed(f"{LIMIT_ENV} is not a number")
    if not math.isfinite(limit) or limit <= 0:
        raise NotAllowed(f"{LIMIT_ENV} is not set to an amount above 0, so speed tests are off")
    if limit > MAX_MONTHLY_LIMIT_USD:
        raise NotAllowed(f"{LIMIT_ENV} is above ${MAX_MONTHLY_LIMIT_USD:g}, the most this script accepts")
    if not 1 <= runs_this_month <= RUNS_PER_MONTH:
        raise NotAllowed(f"run {runs_this_month} this month, and the limit is shared by {RUNS_PER_MONTH}")
    return limit / RUNS_PER_MONTH


@dataclass
class Target:
    model: PricingMetrics
    latencies: List[float] = field(default_factory=list)
    throughputs: List[float] = field(default_factory=list)
    problems: List[str] = field(default_factory=list)  # one per failed request

    @property
    def worst_case(self) -> float:
        """The most one request can cost: a token is never shorter than one character of this prompt."""
        return ((len(PROMPT) + OVERHEAD_TOKENS) * self.model.cost_per_input_token
                + MAX_OUTPUT_TOKENS * self.model.cost_per_output_token)


class Budget:
    """Money set aside before a request and corrected after it."""

    def __init__(self, limit: float):
        self.limit, self.spent = limit, 0.0

    def reserve(self, amount: float) -> bool:
        if self.spent + amount > self.limit:
            return False
        self.spent += amount
        return True

    def settle(self, reserved: float, actual: float) -> None:
        self.spent += actual - reserved


async def load_targets(listed: Mapping[str, Tuple[str, ...]] = MODELS) -> Tuple[List[Target], List[str]]:
    """The listed models with a usable price, cheapest first, and why any were left out."""
    from src.services.pricing_aggregator import PricingAggregatorService
    aggregator = PricingAggregatorService()
    catalogue, _ = await aggregator.get_all_pricing_async()
    by_name = {(m.provider, m.model_name): m for m in catalogue}
    # Models the catalogue only learns about from a provider's live list get the registry's price
    missing = [
        PricingMetrics(model_name=name, provider=provider, cost_per_input_token=0.0, cost_per_output_token=0.0,
                       price_confirmed=False)
        for provider, names in listed.items() for name in names if (provider, name) not in by_name
    ]
    by_name.update({(m.provider, m.model_name): m for m in await aggregator._finish(missing, False)})

    targets, left_out = [], []
    for provider, names in listed.items():
        for name in names:
            m = by_name.get((provider, name))
            if m is None or m.cost_per_input_token <= 0 or m.cost_per_output_token <= 0:
                left_out.append(f"{name} ({provider}): no known price, so its cost can't be limited")
            elif is_restricted(m):
                left_out.append(f"{name} ({provider}): only approved organizations can use it")
            else:
                targets.append(Target(m))
    return sorted(targets, key=lambda t: t.worst_case), left_out


async def time_one(target: Target, api_key: str, budget: Budget, executor_factory: Callable = get_executor,
                   clock: Callable[[], float] = time.perf_counter) -> None:
    """Send one request whose worst case is already reserved, and record how fast it was."""
    m, reserved = target.model, target.worst_case
    executor = executor_factory(EXECUTABLE_PROVIDERS[m.provider], timeout_s=TIMEOUT_S)
    request = ChatRequest(model=m.model_name, messages=[{"role": "user", "content": PROMPT}],
                          max_tokens=MAX_OUTPUT_TOKENS, reasoning_model=m.is_reasoning_model)
    first = tokens_in = tokens_out = None

    async def consume() -> None:
        nonlocal first, tokens_in, tokens_out
        async for event in executor.stream(request, api_key):
            if event.kind == EVENT_DELTA and first is None:
                first = clock()
            elif event.kind == EVENT_USAGE:
                tokens_in = event.input_tokens if event.input_tokens is not None else tokens_in
                tokens_out = event.output_tokens if event.output_tokens is not None else tokens_out

    started = clock()
    try:
        await asyncio.wait_for(consume(), timeout=TIMEOUT_S)
    except (asyncio.TimeoutError, ExecutorError) as exc:
        outcome = exc.outcome if isinstance(exc, ExecutorError) else OUTCOME_TIMEOUT
        refused = isinstance(exc, ExecutorError) and first is None and (exc.http_status or 0) >= 400
        if refused and outcome != OUTCOME_SERVER_ERROR:
            budget.settle(reserved, 0.0)  # refused before any work, so nothing is billed
        target.problems.append(outcome)
        return
    finished = clock()
    if not tokens_out:
        target.problems.append("no token count reported")
        return
    budget.settle(reserved, (tokens_in if tokens_in is not None else len(PROMPT) + OVERHEAD_TOKENS)
                  * m.cost_per_input_token + tokens_out * m.cost_per_output_token)
    if first is None:
        target.problems.append(f"no answer within {MAX_OUTPUT_TOKENS} tokens")
        return
    target.latencies.append((first - started) * 1000)
    target.throughputs.append(tokens_out / max(finished - started, 1e-6))


async def run_tests(targets: List[Target], keys: Mapping[str, str], budget: Budget, **seams: Any) -> None:
    """One request at a time, in rounds. A model that fails twice is left alone."""
    for _ in range(TESTS_PER_MODEL):
        for target in targets:
            if len(target.problems) < MAX_FAILURES and budget.reserve(target.worst_case):
                await time_one(target, keys[target.model.provider], budget, **seams)


def document(targets: List[Target], previous: Dict[str, Any], today: date) -> Dict[str, Any]:
    """The new file: this run's measurements over the earlier ones that are still current."""
    kept = {
        provider: {name: entry for name, entry in entries.items() if is_current(entry, today)}
        for provider, entries in previous["measurements"].items()
    }
    for t in targets:
        if len(t.latencies) >= MIN_TESTS:
            kept.setdefault(t.model.provider, {})[t.model.model_name] = {
                "latency_ms": round(median(t.latencies)),
                "throughput": round(median(t.throughputs), 1),
                "tests": len(t.latencies),
                "measured_on": today.isoformat(),
            }
    return {**previous, "measurements": {p: dict(sorted(e.items())) for p, e in sorted(kept.items()) if e}}


def report(targets: List[Target], left_out: List[str], budget: Budget) -> str:
    lines = [f"Cost of this run: at most ${budget.spent:.4f} of the ${budget.limit:.2f} it may spend.", ""]
    for t in targets:
        name, n = f"{t.model.model_name} ({t.model.provider})", len(t.latencies)
        if n >= MIN_TESTS:
            lines.append(f"- {name}: first word after {median(t.latencies):.0f} ms, "
                         f"{median(t.throughputs):.1f} tokens per second, {n} tests")
        else:
            why = ", ".join(t.problems) or "the spending limit was reached"
            lines.append(f"- {name}: not updated, {n} good tests ({why})")
    return "\n".join(lines + [f"- Left out: {reason}" for reason in left_out])


def plan(targets: List[Target], left_out: List[str]) -> str:
    total = TESTS_PER_MODEL * sum(t.worst_case for t in targets)
    lines = [f"{len(targets)} models, {TESTS_PER_MODEL} requests each. Nothing was sent.",
             f"If every request used all {MAX_OUTPUT_TOKENS} output tokens, a run would cost ${total:.2f}. "
             "The spending limit stops it earlier.", ""]
    lines += [f"- {t.model.model_name} ({t.model.provider}): up to ${t.worst_case:.4f} a request, "
              f"key {key_env(t.model.provider)}" for t in targets]
    return "\n".join(lines + [f"- Left out: {reason}" for reason in left_out])


async def _main(args: argparse.Namespace, env: Mapping[str, str]) -> int:
    if not args.run:
        print(plan(*await load_targets()))
        return 0
    try:
        budget = Budget(run_budget(env, args.runs_this_month))
        keys = {p: (env.get(key_env(p)) or "").strip() for p in MODELS}
        keys = {p: k for p, k in keys.items() if k}
        if not keys:
            raise NotAllowed("no SPEED_TEST_<PROVIDER>_API_KEY is set")
    except NotAllowed as exc:
        print(f"Nothing was sent: {exc}.")
        return 0
    targets, left_out = await load_targets({p: names for p, names in MODELS.items() if p in keys})
    previous = json.loads(args.out.read_text(encoding="utf-8"))
    await run_tests(targets, keys, budget)
    print(report(targets, left_out, budget))
    if any(len(t.latencies) >= MIN_TESTS for t in targets):
        doc = document(targets, previous, datetime.now(UTC).date())
        args.out.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    return 0


def main(argv: Optional[List[str]] = None, env: Optional[Mapping[str, str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", action="store_true", help="send the requests, which costs money (default: plan only)")
    ap.add_argument("--runs-this-month", type=int, default=0, help="runs started this month, this one included")
    ap.add_argument("--out", type=Path, default=DEFAULT_SPEEDS_PATH, help="measurement file")
    return asyncio.run(_main(ap.parse_args(argv), os.environ if env is None else env))


if __name__ == "__main__":
    sys.exit(main())
