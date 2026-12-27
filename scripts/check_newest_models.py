#!/usr/bin/env python3
"""Fail when a main maker's newest model is missing from the catalogue.

The weekly pickup only adds models for the providers named in its
``--providers`` list. Until v1.92.0 that list held no model maker, so the
catalogue sat one Claude and one Gemini generation behind and nothing said so.
This check reads the reference registry the way the pickup does and asks one
question per model family ("claude-opus", "gemini-flash-lite", ...): is the
highest version the registry prices also in our catalogue?

Makers the pickup covers (``REQUIRED_MAKERS``) fail the check. Makers it does
not cover yet (``REPORTED_MAKERS``) are listed as warnings only: the live
service also learns their models from the maker's own model list when an API key
is set, which this repository-side check cannot see.

It also warns when an entry in ``src/services/model_access.py`` (who can use a
model) was read from the maker's page more than 90 days ago, and when a model
the pickup added looks small by name but has no entry in
``src/services/model_sizes.py``.

    python scripts/check_newest_models.py                    # live registry
    python scripts/check_newest_models.py --snapshot-only    # vendored snapshot, no network
    python scripts/check_newest_models.py --markdown         # GitHub step summary

Exit status: 0 = nothing missing for a required maker, 1 = something is
missing, 2 = the check could not run.
"""
import argparse
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))

import pickup_registry_models as pickup  # noqa: E402
from src.services.model_access import stale_entries  # noqa: E402
from src.services.model_sizes import unrecorded_small_names  # noqa: E402

REQUIRED_MAKERS = ("Anthropic", "Google")
REPORTED_MAKERS = ("OpenAI", "xAI")

# A name's version is its numeric parts; everything else is its family.
_VERSION_RE = re.compile(r"^v?\d{1,3}(?:\.\d{1,3})?$")
_DATE_RE = re.compile(r"^\d{4,8}$")
# A preview or beta counts as its family's version, so it cannot hide a gap.
_STAGE_WORDS = frozenset({"preview", "beta", "experimental", "latest"})

Version = Tuple[float, ...]


def family_and_version(name: str) -> Tuple[str, Version]:
    """Split a model name: ``claude-opus-5-6`` -> ("claude-opus", (5, 6)).

    Dotted parts compare as decimals (grok-4.20 is older than grok-4.7) and
    dates such as ``-20251101`` belong to neither half.
    """
    family: List[str] = []
    version: List[float] = []
    for part in name.lower().split("/")[-1].split("-"):
        if _DATE_RE.match(part) or part in _STAGE_WORDS:
            continue
        if _VERSION_RE.match(part):
            version.append(float(part.lstrip("v")))
        else:
            family.append(part)
    return "-".join(family), tuple(version)


def missing_newest(catalogue: Iterable[str], absent: Iterable[str]) -> List[str]:
    """The *absent* registry models that are newer than anything we list in their family."""
    best: Dict[str, Version] = {}
    for name in catalogue:
        family, version = family_and_version(name)
        best[family] = max(best.get(family, version), version)
    newest_absent: Dict[str, Tuple[Version, str]] = {}
    for name in absent:
        if name.lower().endswith("-latest"):
            continue  # a moving alias is not a model of its own
        family, version = family_and_version(name)
        if family in best and version <= best[family]:
            continue
        if family not in newest_absent or version > newest_absent[family][0]:
            newest_absent[family] = (version, name)
    return sorted(name for _, name in newest_absent.values())


def _picked_up_names(out_dir: str) -> List[str]:
    """Every model name the weekly pickup has added, for all providers."""
    names: List[str] = []
    for path in sorted(Path(out_dir).glob("*.json")):
        names.extend(json.loads(path.read_text(encoding="utf-8")).get("models") or {})
    return names


def run(
    *,
    registry: Optional[str] = None,
    snapshot_only: bool = False,
    date: Optional[str] = None,
    required: Iterable[str] = REQUIRED_MAKERS,
    reported: Iterable[str] = REPORTED_MAKERS,
    services: Optional[List[Any]] = None,
    out_dir: str = pickup.DEFAULT_OUT_DIR,
) -> Dict[str, Any]:
    """Compare registry and catalogue for each maker. Writes nothing."""
    required, reported = list(required), list(reported)
    date = date or datetime.now(UTC).date().isoformat()
    report = pickup.run(registry=registry, snapshot_only=snapshot_only, date=date, out_dir=out_dir,
                        providers=required + reported, services=services, apply=False)
    missing = {
        plan["provider"]: missing_newest(plan["catalogue_names"], [a["model"] for a in plan["added"]])
        for plan in report["providers"]
    }
    return {
        "date": date,
        "registry_source": report["registry_source"],
        "missing": {m: missing.get(m, []) for m in required},
        "warnings": {m: missing.get(m, []) for m in reported},
        "stale_access": [
            {"models": list(e.models), "as_of": e.as_of, "source": e.source}
            for e in stale_entries(datetime.fromisoformat(date).date())
        ],
        "unrecorded_sizes": unrecorded_small_names(_picked_up_names(out_dir)),
    }


def render(result: Dict[str, Any], markdown: bool = False) -> str:
    code = pickup._code if markdown else str
    lines = [("## " if markdown else "") + f"Newest-model check ({result['date']})", ""]
    for maker, names in result["missing"].items():
        lines.append(f"- {maker}: " + ("MISSING " + ", ".join(map(code, names)) if names else "up to date"))
    for maker, names in result["warnings"].items():
        if names:
            lines.append(f"- {maker} (warning only, not in the weekly pickup): " + ", ".join(map(code, names)))
    for entry in result["stale_access"]:
        lines.append(f"- Who can use {', '.join(map(code, entry['models']))}: last read {entry['as_of']}, "
                     f"re-check {entry['source']} (warning only)")
    if result["unrecorded_sizes"]:
        lines.append("- Small by name, size not recorded (warning only): "
                     + ", ".join(map(code, result["unrecorded_sizes"]))
                     + ". Read the maker's page and add it to `src/services/model_sizes.py`")
    if any(result["missing"].values()):
        lines += ["", "To fix: merge this week's price update. If the model is still missing there, "
                      "`scripts/pickup_registry_models.py --markdown` says why it was skipped."]
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--registry", default=None, help="local registry JSON (tests)")
    ap.add_argument("--snapshot-only", action="store_true", help="use the vendored snapshot, no network")
    ap.add_argument("--markdown", action="store_true", help="format for a GitHub step summary")
    args = ap.parse_args()
    try:
        result = run(registry=args.registry, snapshot_only=args.snapshot_only)
    except Exception as exc:
        print(f"newest-model check could not run: {exc}", file=sys.stderr)
        return 2
    print(render(result, markdown=args.markdown))
    return 1 if any(result["missing"].values()) else 0


if __name__ == "__main__":
    sys.exit(main())
