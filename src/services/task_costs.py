"""What one attempt at a task costs at each effort level, from published tests (v1.98.0).

A price per token says little about a bill: at maximum effort a model can think for twenty times as
long as at low effort. ``data/task_costs.json`` holds what a test actually cost, entered by hand from
the page a maker published it on. The figures are shown beside our estimates and never change one, a
ranking or a recommendation, because they come from one kind of work and from the makers themselves.

Two rules keep them honest. Results are only ever compared within the same test. And a result is
attached only to the maker's own listing, and only while the price is the one we saw when
we read the result: the same work costs something else on another host or after a price change.
"""
import json
import logging
import math
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

from src.models.pricing import TaskCostLevel, TaskCosts

logger = logging.getLogger(__name__)

DEFAULT_TASK_COSTS_PATH = Path(__file__).resolve().parents[2] / "data" / "task_costs.json"
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
_ABOUT = ("test", "measures", "cost_basis", "score_meaning", "credit", "url", "published_on")

# path -> (mtime_ns, [(price per 1M, result)] by provider and model)
_Results = Dict[Tuple[str, str], List[Tuple[List[float], TaskCosts]]]
_cache: Dict[str, Tuple[int, _Results]] = {}


def task_costs_path() -> Path:
    """The file to read. On Fly the volume hides ``data/``, so settings point at the image copy."""
    try:
        from src.config.settings import settings
        if settings.task_costs_path:
            return Path(settings.task_costs_path)
    except Exception as exc:  # scripts can run without a usable settings environment
        logger.debug("settings unavailable, using the default task cost file: %s", exc)
    return DEFAULT_TASK_COSTS_PATH


def _parse(doc: Dict[str, Any]) -> _Results:
    results: _Results = {}
    for test in doc["tests"]:
        about = {k: test[k] for k in _ABOUT}
        for r in test["results"]:
            levels = [TaskCostLevel(effort=e, **r["levels"][e]) for e in EFFORT_LEVELS if e in r["levels"]]
            results.setdefault((r["provider"], r["model_name"]), []).append(
                (r["price_per_1m"], TaskCosts(**about, levels=levels)))
    return results


def _load() -> _Results:
    path = task_costs_path()
    try:
        mtime = path.stat().st_mtime_ns
        cached = _cache.get(str(path))
        if cached is None or cached[0] != mtime:
            cached = (mtime, _parse(json.loads(path.read_text(encoding="utf-8"))))
            _cache[str(path)] = cached
        return cached[1]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.warning("Published task costs unavailable (%s): %s", path, exc)
        return {}


def attach_task_costs(models: Iterable) -> None:
    """Set ``task_costs`` on every model with a result that still matches its price today."""
    results = _load()
    for m in models:
        now = (m.cost_per_input_token * 1e6, m.cost_per_output_token * 1e6)
        current = [
            costs for price, costs in results.get((m.provider, m.model_name), [])
            if all(math.isclose(a, b, rel_tol=1e-6) for a, b in zip(price, now))
        ]
        m.task_costs = current or None


def compare_at_effort(models: Iterable, effort: str) -> List[Dict[str, Any]]:
    """One table per test: every model with a result at this level, cheapest attempt first."""
    tables: Dict[str, Dict[str, Any]] = {}
    for m in models:
        for costs in m.task_costs or []:
            table = tables.setdefault(costs.test, {**{k: getattr(costs, k) for k in _ABOUT}, "effort": effort,
                                                   "results": []})
            table["results"] += [
                {"model_name": m.model_name, "provider": m.provider, "cost_usd": level.cost_usd, "score": level.score}
                for level in costs.levels if level.effort == effort
            ]
    for table in tables.values():
        table["results"].sort(key=lambda r: r["cost_usd"])
    return [t for t in tables.values() if t["results"]]
