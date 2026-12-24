"""Speeds measured by our own weekly test (v1.97.0).

``data/speed_measurements.json`` is written by ``scripts/measure_speeds.py``, which only runs in the
``speed-test`` workflow and only once the owner has set a spending limit and test keys. The server
reads the file and never times a model itself, so it can't spend anything on a test.

A model with a recent measurement gets its measured latency and throughput, and
``speed_source_kind="measured"`` lets rankings use them. Every other model keeps its estimate, which
never ranks. A measurement is dropped after ``MAX_AGE_DAYS``, so switching the test off turns the
speeds back into estimates instead of serving old ones as current.
"""
import json
import logging
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Optional, Tuple

from src.models.pricing import SpeedMeasurement

logger = logging.getLogger(__name__)

DEFAULT_SPEEDS_PATH = Path(__file__).resolve().parents[2] / "data" / "speed_measurements.json"
MAX_AGE_DAYS = 35  # four weekly tests missed
MIN_TESTS = 3

# path -> (mtime_ns, measurements by provider and model)
_cache: Dict[str, Tuple[int, Dict[str, Dict[str, Any]]]] = {}


def speeds_path() -> Path:
    """The file to read. On Fly the volume hides ``data/``, so settings point at the image copy."""
    try:
        from src.config.settings import settings
        if settings.speed_measurements_path:
            return Path(settings.speed_measurements_path)
    except Exception as exc:  # scripts can run without a usable settings environment
        logger.debug("settings unavailable, using the default speed file: %s", exc)
    return DEFAULT_SPEEDS_PATH


def _load() -> Dict[str, Dict[str, Any]]:
    path = speeds_path()
    try:
        mtime = path.stat().st_mtime_ns
        cached = _cache.get(str(path))
        if cached is None or cached[0] != mtime:
            cached = (mtime, json.loads(path.read_text(encoding="utf-8"))["measurements"])
            _cache[str(path)] = cached
        return cached[1]
    except (OSError, ValueError, KeyError) as exc:
        logger.warning("Speed measurements unavailable (%s): %s", path, exc)
        return {}


def is_current(entry: Dict[str, Any], today: Optional[date] = None) -> bool:
    """Whether a stored measurement has enough tests and is recent enough to serve."""
    age = ((today or datetime.now(UTC).date()) - date.fromisoformat(entry["measured_on"])).days
    return entry["tests"] >= MIN_TESTS and 0 <= age <= MAX_AGE_DAYS


def attach_speeds(models: Iterable, today: Optional[date] = None) -> None:
    """Replace the estimated speed of every model we have measured at this provider.

    The provider and the name must both match exactly: the same model runs at a different speed
    on every host.
    """
    measurements = _load()
    if not measurements:
        return
    for m in models:
        entry = measurements.get(m.provider, {}).get(m.model_name)
        try:
            if entry is None or not is_current(entry, today):
                continue
            detail = SpeedMeasurement(measured_on=entry["measured_on"], tests=entry["tests"])
            latency, throughput = float(entry["latency_ms"]), float(entry["throughput"])
        except (KeyError, TypeError, ValueError) as exc:
            logger.warning("Unusable speed measurement for %s: %s", m.model_name, exc)
            continue
        m.latency_ms, m.throughput = latency, throughput
        m.speed_source_kind, m.speed_measurement = "measured", detail
