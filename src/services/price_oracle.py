"""External price oracle: fills missing prices and detects drift in curated ones.

Why this exists
---------------
``STATIC_PRICING`` is hand-maintained, and two problems follow from that:

1. Newly released models have no price at all, so they ship with
   ``price_confirmed=False`` and are excluded from every cost calculation.
2. Curated prices silently go stale. A cross-check against the reference registry
   found 15 of 54 matched models drifted more than 5%, several by 3-5x — and a
   wrong price is worse than a missing one, because it looks authoritative.

This service reads a community-maintained, machine-readable price registry and:

- **Fills gaps.** A model with no confirmed price gets one, marked with its source
  and fetch date. Strictly better than the 0.0 placeholder it replaces.
- **Flags drift and withholds it.** Where the registry disagrees with a curated
  price by more than the threshold, that price stops being served the moment it's
  detected — it no longer waits on a human to read a weekly report. The number
  itself is never overwritten with the registry's; only whether it gets served is
  affected. Correcting ``STATIC_PRICING`` stays a human decision.

Availability
------------
Fetched on a TTL and cached in memory. On any failure the vendored snapshot in
``data/model_prices_snapshot.json`` is used, so a network outage or blocked egress
degrades freshness but never pricing itself.
"""
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Collection, Dict, List, Optional, Tuple

from src.services.web_client import web_client

logger = logging.getLogger(__name__)

REGISTRY_URL = (
    "https://raw.githubusercontent.com/BerriAI/litellm/main/"
    "model_prices_and_context_window.json"
)
SNAPSHOT_PATH = Path(__file__).resolve().parents[2] / "data" / "model_prices_snapshot.json"


def snapshot_path() -> Path:
    """Where the vendored registry snapshot lives at runtime.

    ``settings.price_snapshot_path`` overrides the repo path: on Fly the persistent volume is
    mounted over ``/app/data`` and hides the image's copy, so fly.toml points this at the
    duplicate the Dockerfile keeps under ``/app/vendored``. Imported lazily so this module
    stays usable from the audit scripts without a settings context.
    """
    try:
        from src.config.settings import settings
        if settings.price_snapshot_path:
            return Path(settings.price_snapshot_path)
    except Exception:  # nosec B110 — settings unavailable (scripts, partial imports)
        pass
    return SNAPSHOT_PATH

DEFAULT_TTL_SECONDS = 86_400  # 24h
DRIFT_THRESHOLD_PCT = 5.0

# Plausibility band for a per-token chat price, USD per 1M tokens. Wide on
# purpose: this catches units mistakes (Cloudflare's table once held per-token
# numbers under a per-1k comment and served every price 1000x too low), not
# expensive models. Shared by tests/test_pricing_integrity.py and the weekly
# registry pickup so a registry entry outside the band is skipped, not added.
PLAUSIBLE_MIN_INPUT_PER_1M = 0.005
PLAUSIBLE_MAX_INPUT_PER_1M = 300.0
PLAUSIBLE_MAX_OUTPUT_PER_1M = 1000.0

# Display ``source`` for any price taken from the registry rather than the
# provider's rate card — runtime gap-fills, data/registry_models/*.json entries
# and registry-labelled STATIC_PRICING entries all render through here so the
# catalogue shows one format per provenance kind.
REGISTRY_SOURCE_PREFIX = "LiteLLM price registry"


# ``best_for`` text of a model found in a provider's live list with no price yet.
# ``fill_missing_prices`` clears it once the model has a price, because a priced
# model does take part in cost comparisons.
UNPRICED_DISCOVERY_NOTE = (
    "Discovered from the provider's live model list. Pricing has not "
    "been confirmed, so this model is excluded from cost comparisons."
)


def registry_source_label(registry_key: Optional[str]) -> str:
    """``source`` string for a registry-sourced price, naming the registry key."""
    return f"{REGISTRY_SOURCE_PREFIX} ({registry_key})"


# Our provider names -> the ``litellm_provider`` values that represent the same
# first party. The same model hosted by different vendors carries genuinely
# different rates (mistral-7b costs one thing on Fireworks and another on
# Snowflake), so a name-only match across providers compares unlike things and
# would "correct" a right price to a wrong one.
PROVIDER_ALIASES: Dict[str, frozenset] = {
    "openai": frozenset({"openai", "text-completion-openai"}),
    "anthropic": frozenset({"anthropic"}),
    # "Google" is the Gemini Developer API (AI Studio) price list. Vertex AI
    # publishes its own, sometimes different, rate for the same model
    # (gemini-2.0-flash was $0.10 vs $0.15 per 1M input), so when both exist
    # a Google-catalogue price must be compared with the `gemini/` entry, not
    # the `vertex_ai/` one — see PROVIDER_PREFERENCE. `vertex_ai` stays in the
    # set because preview models often exist only there, and filling a gap
    # from Vertex beats leaving a current model unpriced.
    "google": frozenset({"gemini", "vertex_ai-language-models", "vertex_ai"}),
    "google vertex ai": frozenset({"vertex_ai-language-models", "vertex_ai", "gemini"}),
    "mistral ai": frozenset({"mistral"}),
    "cohere": frozenset({"cohere", "cohere_chat"}),
    "groq": frozenset({"groq"}),
    "deepseek": frozenset({"deepseek"}),
    "xai": frozenset({"xai"}),
    "perplexity ai": frozenset({"perplexity"}),
    "amazon bedrock": frozenset({"bedrock", "bedrock_converse"}),
    "azure openai": frozenset({"azure", "azure_ai", "azure_text"}),
    "together ai": frozenset({"together_ai"}),
    "fireworks ai": frozenset({"fireworks_ai"}),
    "cerebras": frozenset({"cerebras"}),
    "nvidia nim": frozenset({"nvidia_nim"}),
    "replicate": frozenset({"replicate"}),
    "cloudflare ai": frozenset({"cloudflare"}),
    "ai21": frozenset({"ai21", "ai21_chat"}),
    "ai21 labs": frozenset({"ai21", "ai21_chat"}),      # the catalogue's display name
    "oracle cloud": frozenset({"oci"}),
    "oracle oci": frozenset({"oci"}),                   # the catalogue's display name
    "vertex ai": frozenset({"vertex_ai-language-models", "vertex_ai", "gemini"}),
    "hugging face": frozenset({"huggingface"}),
    # Snowflake Cortex publishes its own per-token rates and the registry
    # carries them under provider "snowflake" (19 entries), so it is a first
    # party here even though the models themselves are third-party.
    "snowflake": frozenset({"snowflake"}),
    # v1.75.0: the five registry-backed hosts added to the catalogue. Their
    # registry keys are provider-prefixed ("deepinfra/Qwen/Qwen3-32B"), so the
    # catalogue lists each model under the key minus that prefix and the
    # "/<name>" suffix match in lookup() resolves it back.
    "deepinfra": frozenset({"deepinfra"}),
    "novita": frozenset({"novita"}),
    "vercel ai gateway": frozenset({"vercel_ai_gateway"}),
    "nebius": frozenset({"nebius"}),
    "databricks": frozenset({"databricks"}),
    # Providers with no first-party registry presence are deliberately absent
    # (PromptQL, Salesforce): they resell other vendors' models at their own
    # rates, so there is nothing safe to compare against.
}


# When one first party has several registry provider values and they carry
# different price lists, this is the order to prefer them in. Only the first
# value that has a candidate is used; the rest are fallbacks, not peers.
PROVIDER_PREFERENCE: Dict[str, tuple] = {
    "google": ("gemini", "vertex_ai-language-models", "vertex_ai"),
    "vertex ai": ("vertex_ai", "vertex_ai-language-models", "gemini"),
    "google vertex ai": ("vertex_ai", "vertex_ai-language-models", "gemini"),
}


def _aliases_for(provider: Optional[str]) -> Optional[frozenset]:
    """Registry provider values that count as the same first party as *provider*.

    Falls back to the provider's own lowercased name when it has no explicit
    mapping, so a provider whose name already matches the registry's works without
    being enumerated — and one that genuinely has no registry presence still
    matches nothing, which is the outcome we want.
    """
    if not provider:
        return None
    key = provider.strip().lower()
    return PROVIDER_ALIASES.get(key) or frozenset({key, key.replace(" ", "_"), key.replace(" ", "")})


@dataclass
class PriceRecord:
    """A per-token price from the registry, normalised to USD per 1k tokens."""

    model_key: str
    input_per_1k: float
    output_per_1k: float
    cache_read_per_1k: Optional[float]
    context_window: Optional[int]
    supports_vision: bool
    supports_function_calling: bool
    provider: Optional[str]
    # ISO date the provider shut the model down, when the registry knows it.
    deprecation_date: Optional[str] = None


@dataclass
class DriftFinding:
    """A curated price that disagrees with the registry."""

    model_name: str
    provider: str
    ours_per_1m: float
    registry_per_1m: float
    pct_difference: float
    direction: str  # "overstated" | "understated"
    price_as_of: Optional[str]
    # v1.74.0: output prices are compared too. ``basis`` names which side
    # produced ``pct_difference`` (the larger disagreement wins).
    ours_out_per_1m: Optional[float] = None
    registry_out_per_1m: Optional[float] = None
    basis: str = "input"

    def as_dict(self) -> Dict[str, Any]:
        d = {
            "model_name": self.model_name,
            "provider": self.provider,
            "our_input_cost_per_1m_usd": round(self.ours_per_1m, 4),
            "registry_input_cost_per_1m_usd": round(self.registry_per_1m, 4),
            "pct_difference": round(self.pct_difference, 1),
            "direction": self.direction,
            "basis": self.basis,
            "our_price_as_of": self.price_as_of,
        }
        if self.ours_out_per_1m is not None and self.registry_out_per_1m is not None:
            d["our_output_cost_per_1m_usd"] = round(self.ours_out_per_1m, 4)
            d["registry_output_cost_per_1m_usd"] = round(self.registry_out_per_1m, 4)
        return d


class PriceOracle:
    """Loads the reference registry and answers price lookups against it."""

    def __init__(self, ttl_seconds: int = DEFAULT_TTL_SECONDS):
        self._ttl = ttl_seconds
        self._records: Dict[str, PriceRecord] = {}
        self._fetched_at: Optional[datetime] = None
        self._source: Optional[str] = None
        # name -> records whose key matches it by suffix, slash tail or dot tail
        # (see lookup()); built once per load so a lookup is a dict probe, not a
        # scan of every registry key.
        self._tail_index: Dict[str, List[PriceRecord]] = {}
        self._indexed_records: Optional[Dict[str, PriceRecord]] = None

    # -- loading -----------------------------------------------------------

    def _is_fresh(self) -> bool:
        if not self._records or self._fetched_at is None:
            return False
        return (datetime.now(UTC) - self._fetched_at).total_seconds() < self._ttl

    async def load(self, force: bool = False) -> None:
        """Populate the registry, preferring a live fetch and falling back to the snapshot."""
        if self._is_fresh() and not force:
            return

        raw = await self._fetch_remote()
        source = REGISTRY_URL
        if raw is None:
            raw = self._read_snapshot()
            source = str(snapshot_path())

        if not raw:
            logger.warning("Price oracle unavailable: no remote data and no usable snapshot")
            return

        self.load_from_dict(raw, source)
        logger.info("Price oracle loaded %d model(s) from %s", len(self._records), source)

    def load_from_dict(self, raw: Dict[str, Any], source: str) -> None:
        """Populate the registry from an already-fetched raw registry dict.

        Used by scripts/pickup_registry_models.py (``--registry PATH`` for
        tests, ``--snapshot-only`` for the deterministic initial population) so
        the same parsing and lookup rules apply whatever the data's origin.
        """
        self._records = self._parse(raw or {})
        self._fetched_at = datetime.now(UTC)
        self._source = source
        self._tail_index = self._build_tail_index(self._records)
        self._indexed_records = self._records

    async def _fetch_remote(self) -> Optional[Dict[str, Any]]:
        try:
            async with web_client(20.0) as client:
                resp = await client.get(REGISTRY_URL)
                resp.raise_for_status()
                return resp.json()
        except Exception as e:
            logger.warning("Price registry fetch failed (%s); falling back to snapshot", e)
            return None

    def _read_snapshot(self) -> Optional[Dict[str, Any]]:
        try:
            with snapshot_path().open(encoding="utf-8") as fh:
                return json.load(fh)
        except Exception as e:
            logger.warning("Price snapshot unreadable at %s: %s", snapshot_path(), e)
            return None

    @staticmethod
    def _parse(raw: Dict[str, Any]) -> Dict[str, PriceRecord]:
        out: Dict[str, PriceRecord] = {}
        for key, rec in raw.items():
            if not isinstance(rec, dict):
                continue
            if rec.get("mode") not in (None, "chat"):
                continue
            inp = rec.get("input_cost_per_token")
            outp = rec.get("output_cost_per_token")
            if inp is None or outp is None:
                continue
            cache = rec.get("cache_read_input_token_cost")
            out[key.lower()] = PriceRecord(
                model_key=key,
                # registry is USD per token; our convention is USD per 1k tokens
                input_per_1k=float(inp) * 1000,
                output_per_1k=float(outp) * 1000,
                cache_read_per_1k=float(cache) * 1000 if cache is not None else None,
                context_window=rec.get("max_input_tokens"),
                supports_vision=bool(rec.get("supports_vision", False)),
                supports_function_calling=bool(rec.get("supports_function_calling", False)),
                provider=rec.get("litellm_provider"),
                deprecation_date=rec.get("deprecation_date") or None,
            )
        return out

    # -- lookup ------------------------------------------------------------

    def lookup(
        self,
        model_name: str,
        provider: Optional[str] = None,
        require_provider_match: bool = False,
    ) -> Optional[PriceRecord]:
        """Find a registry price for a model name.

        Registry keys are sometimes bare (``claude-sonnet-5``) and sometimes
        namespaced (``anthropic/claude-sonnet-5``, ``us.anthropic.claude-opus-5``),
        so match on the final segment when there is no exact hit.

        When *provider* is given, entries from that first party win. This matters:
        ``mixtral-8x7b`` exists in the registry only under Fireworks, and applying
        that rate to the Snowflake-hosted model would replace a correct price with
        a wrong one. Set *require_provider_match* to return nothing rather than
        fall back to another vendor's entry.
        """
        if not model_name:
            return None
        name = model_name.lower()
        aliases = _aliases_for(provider)

        if self._indexed_records is not self._records:
            # Defensive: _records is only ever assigned by load_from_dict, which
            # rebuilds the index; this keeps a direct assignment from going stale.
            self._tail_index = self._build_tail_index(self._records)
            self._indexed_records = self._records

        candidates = []
        exact = self._records.get(name)
        if exact:
            candidates.append(exact)
        # Namespaced keys matching this name, in registry order (see
        # _build_tail_index for the three key shapes).
        candidates.extend(rec for rec in self._tail_index.get(name, ()) if rec is not exact)

        if not candidates:
            return None

        if aliases:
            provider_matches = [
                rec for rec in candidates if rec.provider and rec.provider.lower() in aliases
            ]
            preference = PROVIDER_PREFERENCE.get(provider.strip().lower()) if provider else None
            if provider_matches and preference:
                for preferred in preference:
                    narrowed = [r for r in provider_matches if r.provider.lower() == preferred]
                    if narrowed:
                        provider_matches = narrowed
                        break
            if provider_matches:
                return self._resolve_agreeing_candidate(provider_matches)

        if require_provider_match:
            return None
        return candidates[0]

    @staticmethod
    def _build_tail_index(records: Dict[str, "PriceRecord"]) -> Dict[str, List["PriceRecord"]]:
        """Map every name a registry key can be looked up by to its records.

        Three shapes of namespaced key all mean "this model under a provider
        prefix", so a curated name must match any of them:
          fireworks_ai/accounts/fireworks/models/llama-v3p3-70b-instruct
            -> the curated name is itself multi-segment; match on any
               "/"-delimited suffix
          cerebras/llama3.1-8b, vertex_ai/gemini-2.0-flash
            -> single segment containing a dot; match on the slash tail
          us.anthropic.dotted-model
            -> Bedrock's dotted cross-region keys; match on the dot tail
        Before v1.73.11 only the dot tail was compared, which silently never
        matched any curated name containing "." or "/" — most of Fireworks,
        Together, Cerebras, Vertex, Cloudflare and Replicate — so those prices
        were neither drift-checked nor reconfirmable.

        Each record is listed once per distinct name, in registry order, so
        ``lookup()`` sees exactly the candidates (and the same first-seen
        order) a scan of every key would produce. v1.75.0 quadrupled the
        catalogue; with ~3,200 registry keys the scan made one aggregator
        pass cost seconds and the test suite half an hour.
        """
        index: Dict[str, List[PriceRecord]] = {}
        for key, rec in records.items():
            names = set()
            start = key.find("/")
            while start != -1:
                names.add(key[start + 1:])
                start = key.find("/", start + 1)
            slash_tail = key.rsplit("/", 1)[-1]
            names.add(slash_tail)
            names.add(slash_tail.rsplit(".", 1)[-1])
            for name in names:
                index.setdefault(name, []).append(rec)
        return index

    @staticmethod
    def _resolve_agreeing_candidate(records: List["PriceRecord"]) -> "PriceRecord":
        """Pick one record when several same-provider registry entries exist.

        Region- and tier-specific variants live under deeper keys
        (``azure/eu/gpt-4o``, ``bedrock/us-gov-east-1/...``) beside the bare
        canonical key (``azure/gpt-4o``). They are different SKUs at different
        prices -- Azure's Data Zone tier is exactly +10% over Global Standard --
        not noisy duplicates, so a majority vote across all of them is the
        wrong model. v1.72.3 introduced that vote to "rescue" ``o1-mini``, whose
        bare key disagreed with two regionals; the audit later showed the bare
        key was right and the curated price was the regional tier. The day the
        registry added ``eu``/``us`` entries for five more Azure models, the
        same vote withheld five correct prices as drift.

        Prefer the shallowest key: the bare entry is canonical and the curated
        table is the default tier, so compare like with like. The vote remains
        only as a fallback among equal-depth candidates (dated snapshots, or a
        set with no bare key), first-seen on ties so the result is
        deterministic. Dotted cross-region Bedrock keys (``us.anthropic....``)
        have no slash and share depth 0 with the bare ``anthropic....`` key;
        they vote as equals, which is the pre-existing behaviour for that shape.
        """
        if len(records) == 1:
            return records[0]
        min_depth = min(rec.model_key.count("/") for rec in records)
        shallowest = [rec for rec in records if rec.model_key.count("/") == min_depth]
        if len(shallowest) == 1:
            return shallowest[0]
        counts: Dict[tuple, int] = {}
        first_seen: Dict[tuple, PriceRecord] = {}
        for rec in shallowest:
            key = (rec.input_per_1k, rec.output_per_1k)
            counts[key] = counts.get(key, 0) + 1
            first_seen.setdefault(key, rec)
        best_key = max(counts, key=lambda k: counts[k])
        return first_seen[best_key]

    @property
    def loaded(self) -> bool:
        return bool(self._records)

    @property
    def records(self) -> Dict[str, PriceRecord]:
        """All parsed records keyed by lowercased registry key (read-only use)."""
        return self._records

    @property
    def model_count(self) -> int:
        return len(self._records)

    @property
    def source(self) -> Optional[str]:
        return self._source

    @property
    def fetched_at(self) -> Optional[str]:
        return self._fetched_at.date().isoformat() if self._fetched_at else None

    # -- gap filling -------------------------------------------------------

    def fill_missing_prices(self, models: List[Any]) -> int:
        """Give unconfirmed models a real price from the registry.

        Only touches models that have no confirmed price — a curated price is never
        overwritten here. Returns how many were filled.
        """
        if not self.loaded:
            return 0

        filled = 0
        for m in models:
            if getattr(m, "price_confirmed", True):
                continue
            # Require the same first party. A price from another host is not this
            # model's price, and a wrong number is worse than a missing one.
            rec = self.lookup(m.model_name, m.provider, require_provider_match=True)
            if rec is None:
                continue

            m.cost_per_input_token = rec.input_per_1k / 1000
            m.cost_per_output_token = rec.output_per_1k / 1000
            if rec.context_window and not m.context_window:
                m.context_window = rec.context_window
            if rec.supports_vision:
                m.supports_vision = True
            if rec.supports_function_calling:
                m.supports_function_calling = True
            m.price_confirmed = True
            m.price_as_of = self.fetched_at
            m.source = registry_source_label(rec.model_key)
            # v1.75.0: machine-readable provenance. The source string above is
            # for display; consumers that need to tell a provider-confirmed
            # price from a registry one read these two fields.
            m.price_source_kind = "registry"
            m.registry_key = rec.model_key
            if getattr(m, "best_for", None) == UNPRICED_DISCOVERY_NOTE:
                m.best_for = None
            filled += 1

        if filled:
            logger.info("Price oracle filled %d previously unpriced model(s)", filled)
        return filled

    # -- cached input ------------------------------------------------------

    def attach_cached_prices(self, models: List[Any]) -> int:
        """Set each model's own price for reused (cached) input from the registry.

        Same first party only, as everywhere else here. A registry value of 0
        beside a real input price, or one above the input price, is a data error
        rather than a price, so it is left unset. Returns how many were set.
        """
        if not self.loaded:
            return 0
        attached = 0
        for m in models:
            if getattr(m, "pricing_model", "per_token") != "per_token":
                continue
            rec = self.lookup(m.model_name, m.provider, require_provider_match=True)
            if rec is None or rec.cache_read_per_1k is None:
                continue
            if not 0 < rec.cache_read_per_1k <= rec.input_per_1k:
                continue
            m.cost_per_cached_input_token = rec.cache_read_per_1k / 1000
            attached += 1
        return attached

    # -- retirement --------------------------------------------------------

    def withhold_retired(self, models: List[Any], today: Optional[str] = None) -> List[Any]:
        """Withhold models whose provider has shut them down.

        The registry carries ``deprecation_date`` for most first-party entries
        (875 at the time of writing, a third already past). When the same
        provider's record for a curated model has a date that has passed, the
        model is withheld from cost math and ``retired_on`` is set, so it stays
        visible as retired rather than vanishing or, worse, being priced as if
        it were still for sale. Deleting the entry is left to a human-merged
        PR (``scripts/retire_models.py``, run weekly).

        Returns the models that were retired by this call.
        """
        if not self.loaded:
            return []
        today = today or datetime.now(UTC).date().isoformat()
        retired: List[Any] = []
        for m in models:
            if getattr(m, "pricing_model", "per_token") != "per_token":
                continue
            rec = self.lookup(m.model_name, m.provider, require_provider_match=True)
            if rec is None or not rec.deprecation_date:
                continue
            if rec.deprecation_date <= today:
                m.price_confirmed = False
                m.retired_on = rec.deprecation_date
                retired.append(m)
        if retired:
            logger.warning(
                "Price oracle withheld %d retired model(s): %s", len(retired),
                ", ".join(f"{m.model_name}/{m.provider} ({m.retired_on})" for m in retired),
            )
        return retired

    # -- drift detection ---------------------------------------------------

    def find_drift(
        self, models: List[Any], threshold_pct: float = DRIFT_THRESHOLD_PCT
    ) -> List[DriftFinding]:
        """Report curated prices that disagree with the registry. Never mutates.

        Skips models with no real price to compare (a 0.0 placeholder means
        never-priced, not disputed) rather than skipping on ``price_confirmed``.
        That distinction matters: a model ``demote_drifted()`` just withheld is
        unconfirmed but still holds its original curated price, and must keep
        showing up here — otherwise the audit would go silent on exactly the
        models it most needs to flag.

        Registry-sourced models are compared too (v1.75.0). One filled at
        runtime resolves to the very record it was filled from and yields 0%
        drift, so it is silent here. One stored in ``data/registry_models/``
        by the weekly pickup carries the registry's price *as of that run*; if
        the live registry has since moved it by more than the threshold, it is
        reported — and withheld by ``demote_drifted`` — until the next pickup
        PR re-syncs it. A number the registry no longer stands behind should
        not be served as if it did.
        """
        if not self.loaded:
            return []

        findings: List[DriftFinding] = []
        for m in models:
            if getattr(m, "cost_per_input_token", 0) <= 0:
                continue

            # Only compare like with like — see lookup() for why cross-vendor
            # matches would report false drift.
            rec = self.lookup(m.model_name, m.provider, require_provider_match=True)
            if rec is None:
                continue

            ours = m.cost_per_input_token * 1_000_000
            theirs = rec.input_per_1k / 1000 * 1_000_000
            if theirs <= 0 or ours <= 0:
                continue

            pct_in = (ours - theirs) / theirs * 100
            # v1.74.0: compare output too. Replicate's Mixtral output was 4x off
            # while its input was within tolerance; input-only checking missed it.
            ours_out = m.cost_per_output_token * 1_000_000
            theirs_out = rec.output_per_1k / 1000 * 1_000_000
            pct_out = (ours_out - theirs_out) / theirs_out * 100 if theirs_out > 0 and ours_out > 0 else 0.0

            pct, basis = (pct_in, "input") if abs(pct_in) >= abs(pct_out) else (pct_out, "output")
            if abs(pct) < threshold_pct:
                continue

            findings.append(DriftFinding(
                model_name=m.model_name,
                provider=m.provider,
                ours_per_1m=ours,
                registry_per_1m=theirs,
                pct_difference=abs(pct),
                direction="overstated" if pct > 0 else "understated",
                price_as_of=getattr(m, "price_as_of", None),
                ours_out_per_1m=ours_out,
                registry_out_per_1m=theirs_out,
                basis=basis,
            ))

        findings.sort(key=lambda f: f.pct_difference, reverse=True)
        return findings

    # -- drift withholding ---------------------------------------------------

    def demote_drifted(
        self,
        models: List[Any],
        threshold_pct: float = DRIFT_THRESHOLD_PCT,
        keep: Collection[Tuple[str, str]] = (),
    ) -> List[DriftFinding]:
        """Withhold curated prices that disagree with the registry from serving.

        Sets ``price_confirmed = False`` on every drifted model so it stops
        winning cost comparisons the instant drift is detected, rather than
        waiting on a human to notice a weekly report. The disputed price value
        itself is left untouched — this withholds a number we no longer trust,
        it does not silently replace it with the registry's. Returns the same
        findings ``find_drift()`` would, so callers can report what was
        withheld and why.

        *keep* holds ``(model_name, provider)`` pairs whose price was read on the
        provider's own page (``price_pages.recently_read``). The registry can be
        wrong too, so those are neither withheld nor returned.
        """
        findings = self.find_drift(
            [m for m in models if (m.model_name, m.provider) not in keep], threshold_pct=threshold_pct
        )
        if not findings:
            return findings

        demoted = {(f.model_name, f.provider) for f in findings}
        for m in models:
            if (m.model_name, m.provider) in demoted:
                m.price_confirmed = False

        logger.warning(
            "Price oracle withheld %d model(s) from serving due to drift >%.0f%%: %s",
            len(demoted), threshold_pct,
            ", ".join(f"{n}/{p}" for n, p in sorted(demoted)),
        )
        return findings


# ---- Singleton wiring -------------------------------------------------------

_oracle: Optional[PriceOracle] = None


def get_price_oracle() -> PriceOracle:
    """Return the process-wide PriceOracle, creating it on first use."""
    global _oracle
    if _oracle is None:
        _oracle = PriceOracle()
    return _oracle


def reset_price_oracle() -> None:
    """Drop the singleton. Used by tests to avoid cross-test cache bleed."""
    global _oracle
    _oracle = None


def set_price_oracle(oracle: Optional[PriceOracle]) -> None:
    """Install a specific oracle as the process-wide singleton.

    Lets scripts/pickup_registry_models.py point the aggregator at the exact
    registry it is picking from (a local file, or the vendored snapshot) so the
    runtime catalogue and the pickup decisions are made against the same data.
    """
    global _oracle
    _oracle = oracle
