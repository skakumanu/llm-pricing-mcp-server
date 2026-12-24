"""Quality scores for LLM models, every one from a named source (v1.96.0).

``quality_score`` (0-100) is half a model's Epoch Capabilities Index: one number Epoch AI fits
from more than 50 public benchmarks, where Claude 3.5 Sonnet is 130 and GPT-5 is 150. Halving it
keeps the 0-100 scale callers already use for ``min_quality_score`` and leaves room above today's
best model. A model the index does not cover has no score, which is better than a guess: until
v1.96.0 the scores were set by hand, and most GPT-5, GPT-6, Gemini 3 and Gemini 4 models had none.

The scores live in ``data/quality_scores.json``, written by ``scripts/refresh_quality_scores.py``
and re-checked weekly. Nothing is fetched while serving a request.

Data: Epoch AI, "Capabilities & benchmarking", https://epoch.ai/benchmarks, CC BY 4.0.
"""
import json
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from src.models.pricing import PricingMetrics, QualitySource
from src.services.model_names import strip_host

logger = logging.getLogger(__name__)

DEFAULT_SCORES_PATH = Path(__file__).resolve().parents[2] / "data" / "quality_scores.json"

# Where a host's name for a model differs from Epoch's. None means "never score this name": it
# would otherwise match a different model. Names here have no host in front (see strip_host).
ALIASES: Dict[str, Optional[str]] = {
    # The undated name serves this snapshot.
    "gpt-4o": "GPT-4o (Aug 2024)",
    "gpt-4o-2024-05-13": "GPT-4o (May 2024)",
    "gpt-4o-2024-11-20": "GPT-4o (Nov 2024)",
    "gpt-4-turbo": "GPT-4 Turbo (Apr 2024)",
    "gpt-3.5-turbo": "GPT-3.5 Turbo (Jan 2024)",
    "gpt-35-turbo": "GPT-3.5 Turbo (Jan 2024)",
    "gpt-3.5-turbo-instruct": None,
    "claude-4-opus": "Claude Opus 4",
    "claude-4-sonnet": "Claude Sonnet 4",
    "claude-3-7-sonnet-latest": "Claude 3.7 Sonnet",
    "claude-3-5-sonnet-20241022": "Claude 3.5 Sonnet (October 2024)",
    "gemini-2.5-pro": "Gemini 2.5 Pro (Jun 2025)",
    "gemini-2.5-flash": "Gemini 2.5 Flash (Jun 2025)",
    "gemini-2.5-flash-lite": "Gemini 2.5 Flash-Lite (Jun 2025)",
    "grok-2": "Grok-2 (Dec 2024)",
    "kimi-k2": "Kimi K2 (Jul 2025)",
    "kimi-k2-0905": None,
    "deepseek-v3-0324": "DeepSeek-V3 (Mar 2025)",
    "deepseek-r1-0528": "DeepSeek-R1 (May 2025)",
    "qwen3-235b-a22b-instruct-2507": "Qwen3-235B-A22B-Instruct (Jul 2025)",
    "qwen3-235b-a22b-thinking-2507": "Qwen3-235B-A22B-Thinking (Jul 2025)",
    "qwen3-30b-a3b-instruct-2507": "Qwen3-30B-A3B-Instruct (Jul 2025)",
    "llama-4-maverick-17b-128e": "Llama 4 Maverick",
    "llama-4-scout-17b-16e": "Llama 4 Scout",
    "llama-3.2-90b-vision": "Llama 3.2 90B",
    "llama-2-70b-chat": "Llama 2-70B",
    "llama-v3p3-70b": "Llama 3.3 70B",
    "llama-v3p2-90b-vision": "Llama 3.2 90B",
    "llama-v3p1-405b": "Llama 3.1-405B",
    "llama-v3p1-70b": "Llama 3.1-70B",
    "qwen2p5-72b": "Qwen2.5-72B",
    "mistral-large-2407": "Mistral Large 2 (Jul 2024)",
    "mistral-medium-latest": "Mistral Medium 3.5",  # docs.mistral.ai/models/overview, read 2026-12-23
    "mistral-large": None,  # which version a host means by the bare name is not stated
    "nemotron-3-ultra-550b-a55b": "Nemotron 3 Ultra",
    "nvidia-nemotron-3-ultra-550b-a55b": "Nemotron 3 Ultra",
    "seed-2.0-pro": "Doubao-Seed-2.0 Pro",
    "seed-1.8": "Doubao Seed 1.8",
    "glm-5-turbo": None,  # a separate model, not GLM-5 served faster
}

# One trailing part that does not change which model it is: a date, a revision, or how a host
# serves it. "latest" is not here: that name moves to a new model without notice.
_SUFFIX = re.compile(
    r"[-@:](?:\d{4}-\d{2}-\d{2}|\d{2}-\d{4}|\d{3,8}|v\d+(?:[.:]\d+)*|instruct|turbo|preview|it|fp8)$"
)


def _key(name: str) -> Tuple[str, ...]:
    """Runs of letters and of digits, so "Qwen 3.8 Max", "qwen3.8-max" and "qwen3-8-max" agree."""
    return tuple(re.findall(r"[a-z]+|\d+", name.lower()))


_ALIASES_BY_KEY = {_key(name): epoch_name for name, epoch_name in ALIASES.items()}

# path -> (mtime_ns, document, index of Epoch's names by _key)
_cache: Dict[str, Tuple[int, Dict[str, Any], Dict[Tuple[str, ...], str]]] = {}


def scores_path() -> Path:
    """The score file to read. On Fly the volume hides ``data/``, so settings point at the image copy."""
    try:
        from src.config.settings import settings
        if settings.quality_scores_path:
            return Path(settings.quality_scores_path)
    except Exception as exc:  # scripts can run without a usable settings environment
        logger.debug("settings unavailable, using the default score file: %s", exc)
    return DEFAULT_SCORES_PATH


def _load() -> Tuple[Dict[str, Any], Dict[Tuple[str, ...], str]]:
    path = scores_path()
    try:
        mtime = path.stat().st_mtime_ns
        cached = _cache.get(str(path))
        if cached is None or cached[0] != mtime:
            doc = json.loads(path.read_text(encoding="utf-8"))
            cached = (mtime, doc, {_key(name): name for name in doc["scores"]})
            _cache[str(path)] = cached
        return cached[1], cached[2]
    except (OSError, ValueError, KeyError) as exc:
        logger.warning("Quality scores unavailable (%s): %s", path, exc)
        return {"scores": {}}, {}


def find_epoch_name(model_name: str, epoch_names: Dict[Tuple[str, ...], str]) -> Optional[str]:
    """Epoch's name for this model, or None. The whole name must agree, never just part of it."""
    name = strip_host(model_name)
    while True:
        key = _key(name)
        if key in _ALIASES_BY_KEY:
            return _ALIASES_BY_KEY[key]
        if key in epoch_names:
            return epoch_names[key]
        shorter = _SUFFIX.sub("", name)
        if shorter == name:
            return None
        name = shorter


def to_quality_score(index_value: float) -> float:
    """Half the index, kept within 0-100."""
    return round(min(max(index_value / 2, 0.0), 100.0), 1)


def quality_source(model_name: str) -> Optional[QualitySource]:
    """The published result behind this model's score, or None when there isn't one."""
    doc, epoch_names = _load()
    epoch_name = find_epoch_name(model_name, epoch_names)
    value = doc["scores"].get(epoch_name) if epoch_name else None
    if value is None:
        return None
    return QualitySource(name=doc["source"], model=epoch_name, value=value, url=doc["url"], as_of=doc["as_of"])


async def get_quality_score(model_name: str) -> Optional[float]:
    """Quality score (0-100) for a model, or None when no source covers it."""
    source = quality_source(model_name)
    return to_quality_score(source.value) if source else None


async def enrich_models(models: List[PricingMetrics]) -> List[PricingMetrics]:
    """Attach ``quality_score`` and its ``quality_source`` to each model that has one."""
    for model in models:
        if getattr(model, "quality_score", None) is None:
            source = quality_source(model.model_name)
            if source is not None:
                model.quality_score = to_quality_score(source.value)
                model.quality_source = source
    return models
