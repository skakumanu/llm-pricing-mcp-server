"""Links a price to the provider's own pricing page, where someone read that price (v1.107.0).

``data/price_pages.json`` holds each provider's pricing page, the day it was read and the prices
seen on it, entered by hand. A model gets the link only while the price we serve is the price that
was read, so a link never leads to a page that says something else than we knew. That is stricter
than ``price_source_kind == "provider"``, which says how a price entered the catalogue.
"""
import json
import logging
import math
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_PRICE_PAGES_PATH = Path(__file__).resolve().parents[2] / "data" / "price_pages.json"


class SeenPrice(NamedTuple):
    """A price read on a provider's page, in USD per 1M tokens."""

    price: List[float]
    url: str
    read_on: str
    until: Optional[date]  # last day the page says this price holds


_Pages = Dict[Tuple[str, str], SeenPrice]
_cache: Dict[str, Tuple[int, _Pages]] = {}  # path -> (mtime_ns, prices by provider and model)


def price_pages_path() -> Path:
    """The file to read. On Fly the volume hides ``data/``, so settings point at the image copy."""
    try:
        from src.config.settings import settings
        if settings.price_pages_path:
            return Path(settings.price_pages_path)
    except Exception as exc:  # scripts can run without a usable settings environment
        logger.debug("settings unavailable, using the default price page file: %s", exc)
    return DEFAULT_PRICE_PAGES_PATH


def _parse(doc: Dict[str, Any]) -> _Pages:
    pages: _Pages = {}
    for provider, page in doc["providers"].items():
        until = {name: date.fromisoformat(day) for name, day in page.get("until", {}).items()}
        for name, price in page["prices"].items():
            pages[(provider, name)] = SeenPrice(price, page["url"], page["read_on"], until.get(name))
    return pages


def _load() -> _Pages:
    path = price_pages_path()
    try:
        mtime = path.stat().st_mtime_ns
        cached = _cache.get(str(path))
        if cached is None or cached[0] != mtime:
            cached = (mtime, _parse(json.loads(path.read_text(encoding="utf-8"))))
            _cache[str(path)] = cached
        return cached[1]
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        logger.warning("Price pages unavailable (%s): %s", path, exc)
        return {}


def attach_price_pages(models: Iterable, today: Optional[date] = None) -> None:
    """Set ``price_page_url`` and ``price_page_read_on`` where the served price was read on the page."""
    pages = _load()
    today = today or datetime.now(UTC).date()
    for m in models:
        seen = pages.get((m.provider, m.model_name))
        now = (m.cost_per_input_token * 1e6, m.cost_per_output_token * 1e6)
        matches = bool(
            seen and m.price_confirmed
            and (seen.until is None or today <= seen.until)
            and all(math.isclose(a, b, rel_tol=1e-6) for a, b in zip(seen.price, now))
        )
        m.price_page_url = seen.url if matches else None
        m.price_page_read_on = seen.read_on if matches else None
