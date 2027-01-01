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
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Set, Tuple

logger = logging.getLogger(__name__)

DEFAULT_PRICE_PAGES_PATH = Path(__file__).resolve().parents[2] / "data" / "price_pages.json"

# How long a price read on the provider's page outranks the registry. The same age at which a
# price is reported as stale.
PAGE_READ_VALID_DAYS = 90


class NextPrice(NamedTuple):
    """A price the page announces for a later day, in USD per 1M tokens."""

    starts: date
    price: List[float]
    cached: Optional[float]


class SeenPrice(NamedTuple):
    """A price read on a provider's page, in USD per 1M tokens."""

    price: List[float]
    url: str
    read_on: str
    until: Optional[date]  # last day the page says this price holds
    next: Optional[NextPrice] = None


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
        later = {name: NextPrice(date.fromisoformat(n["from"]), n["price"], n.get("cached"))
                 for name, n in page.get("next", {}).items()}
        other = page.get("pages", {})  # models priced on another page of the same provider
        for name, price in page["prices"].items():
            source = other.get(name, page)
            pages[(provider, name)] = SeenPrice(price, source["url"], source["read_on"], until.get(name), later.get(name))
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


def _seen_at_this_price(model: Any, pages: _Pages, today: date) -> Optional[SeenPrice]:
    seen = pages.get((model.provider, model.model_name))
    if seen is not None and seen.next is not None and today >= seen.next.starts:
        seen = SeenPrice(seen.next.price, seen.url, seen.read_on, None)
    if seen is None or (seen.until is not None and today > seen.until):
        return None
    now = (model.cost_per_input_token * 1e6, model.cost_per_output_token * 1e6)
    return seen if all(math.isclose(a, b, rel_tol=1e-6) for a, b in zip(seen.price, now)) else None


def serve_announced_prices(models: Iterable, today: Optional[date] = None) -> None:
    """From the day a maker's page announced, serve the new price it named (v1.124.0).

    The registry and our own copy of it can be days late. Until both follow, the model would be served at
    its old price or, once they disagree, withheld.
    """
    pages = _load()
    today = today or datetime.now(UTC).date()
    for m in models:
        seen = pages.get((m.provider, m.model_name))
        if seen is None or seen.next is None or today < seen.next.starts or m.retired_on:
            continue
        m.cost_per_input_token, m.cost_per_output_token = (p / 1e6 for p in seen.next.price)
        if seen.next.cached is not None:
            m.cost_per_cached_input_token = seen.next.cached / 1e6
        m.price_confirmed = True


def recently_read(models: Iterable, today: Optional[date] = None) -> Set[Tuple[str, str]]:
    """``(model_name, provider)`` of each price read on the provider's page in the last 90 days.

    The provider's own page beats the registry, so such a price is not withheld when the two
    disagree (v1.111.0). After 90 days the registry counts again until someone rereads the page.
    """
    pages = _load()
    today = today or datetime.now(UTC).date()
    out = set()
    for m in models:
        seen = _seen_at_this_price(m, pages, today)
        if seen and (today - date.fromisoformat(seen.read_on)).days <= PAGE_READ_VALID_DAYS:
            out.add((m.model_name, m.provider))
    return out


def attach_price_pages(models: Iterable, today: Optional[date] = None) -> None:
    """Set ``price_page_url`` and ``price_page_read_on`` where the served price was read on the page."""
    pages = _load()
    today = today or datetime.now(UTC).date()
    for m in models:
        seen = _seen_at_this_price(m, pages, today) if m.price_confirmed else None
        m.price_page_url = seen.url if seen else None
        m.price_page_read_on = seen.read_on if seen else None
