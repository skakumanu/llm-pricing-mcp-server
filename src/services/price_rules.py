"""The makers' rules that change what a request costs: long prompts and batch jobs (v1.124.0).

A price per token is not the whole bill. A long prompt can double the price of the whole request, and an
answer that may come later is often half price. ``data/price_rules.json`` holds those rules, entered by
hand after reading them on the maker's own page. As with ``price_pages``, a rule is attached only to the
maker's own listing and only while the price is the one we saw next to it, so a price change takes an old
rule off instead of multiplying the wrong number.

``cost_calculator.request_cost`` applies them. The calculator page does the same sum in ``bill()``.
"""
import json
import logging
import math
from pathlib import Path
from typing import Any, Dict, Iterable, List, Tuple

from src.models.pricing import PriceRules

logger = logging.getLogger(__name__)

DEFAULT_PRICE_RULES_PATH = Path(__file__).resolve().parents[2] / "data" / "price_rules.json"

_Rules = Dict[Tuple[str, str], Tuple[List[List[float]], PriceRules]]  # (prices per 1M, rules) by provider and model
_cache: Dict[str, Tuple[int, _Rules]] = {}


def price_rules_path() -> Path:
    """The file to read. On Fly the volume hides ``data/``, so settings point at the image copy."""
    try:
        from src.config.settings import settings
        if settings.price_rules_path:
            return Path(settings.price_rules_path)
    except Exception as exc:  # scripts can run without a usable settings environment
        logger.debug("settings unavailable, using the default price rule file: %s", exc)
    return DEFAULT_PRICE_RULES_PATH


def _parse(doc: Dict[str, Any]) -> _Rules:
    rules: _Rules = {}
    for provider, page in doc["providers"].items():
        about = {"url": page["url"], "read_on": page["read_on"]}
        for name, entry in page["models"].items():
            own = {k: v for k, v in entry.items() if k not in ("price", "next_price")}
            prices = [entry[k] for k in ("price", "next_price") if k in entry]
            rules[(provider, name)] = (prices, PriceRules(**{**about, **own}))
    return rules


def _load() -> _Rules:
    path = price_rules_path()
    try:
        mtime = path.stat().st_mtime_ns
        cached = _cache.get(str(path))
        if cached is None or cached[0] != mtime:
            cached = (mtime, _parse(json.loads(path.read_text(encoding="utf-8"))))
            _cache[str(path)] = cached
        return cached[1]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("Price rules unavailable (%s): %s", path, exc)
        return {}


def attach_price_rules(models: Iterable) -> None:
    """Set ``price_rules`` on every model whose rules we read next to the price it still has."""
    rules = _load()
    for m in models:
        prices, found = rules.get((m.provider, m.model_name), ([], None))
        now = (m.cost_per_input_token * 1e6, m.cost_per_output_token * 1e6)
        ok = any(all(math.isclose(a, b, rel_tol=1e-6) for a, b in zip(price, now)) for price in prices)
        m.price_rules = found if ok else None
        if ok and found.batch_x is not None:
            m.batch_available = True
