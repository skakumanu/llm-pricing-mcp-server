#!/usr/bin/env python3
"""Refresh ``data/quality_scores.json`` from the Epoch Capabilities Index.

Every ``quality_score`` the server shows comes from this file (see
``src/services/benchmark_service.py``); nothing is fetched while serving a request. The script
runs weekly from ``.github/workflows/price-audit.yml`` (job ``refresh-quality-scores``), which
opens a PR a human merges. By hand:

    python scripts/refresh_quality_scores.py                          # report only
    python scripts/refresh_quality_scores.py --apply                  # rewrite the file
    python scripts/refresh_quality_scores.py --from-file eci.csv      # a saved download (tests)

Source: https://epoch.ai/data/eci_scores.csv, CC BY 4.0, credit Epoch AI. Before anything is
written the two models that fix the index's scale must still be 130 and 150, few listed models may
disappear, and no score may jump. On any failure the reason is printed, the file is left as it was
and the exit status is 0: the next run tries again.
"""
import argparse
import csv
import io
import json
import math
import sys
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from src.services.benchmark_service import DEFAULT_SCORES_PATH, to_quality_score  # noqa: E402

SOURCE_URL = "https://epoch.ai/data/eci_scores.csv"
SCALE = {"Claude 3.5 Sonnet": 130.0, "GPT-5": 150.0}
MIN_ROWS = 100
MIN_INDEX = 100.0  # below this are models from 2023 that no provider here sells
MAX_MOVE = 10.0
MAX_LOST_SHARE = 0.1
NEAR_TOP = 190.0  # quality_score is half the index, so 200 is the most the scale can show


class RefreshError(Exception):
    """Any reason the file must not be rewritten."""


def parse(text: str) -> Dict[str, float]:
    """``{model name: index}`` from the published CSV, leaving out the oldest models."""
    scores: Dict[str, float] = {}
    for row in csv.DictReader(io.StringIO(text)):
        name = (row.get("Model") or row.get("Display name") or "").strip()
        try:
            value = float(row["eci"])
        except (KeyError, TypeError, ValueError):
            continue
        if name and math.isfinite(value) and value >= MIN_INDEX:
            scores[name] = round(value, 2)
    return scores


def validate(scores: Dict[str, float], previous: Dict[str, float], force: bool = False) -> None:
    """Raise RefreshError naming every problem found."""
    problems: List[str] = []
    if len(scores) < MIN_ROWS:
        problems.append(f"only {len(scores)} models, expected at least {MIN_ROWS}")
    for name, value in SCALE.items():
        if scores.get(name) != value:
            problems.append(f"{name} is {scores.get(name)}, expected {value:g}: the index's scale changed")
    if not force:
        lost = sorted(set(previous) - set(scores))
        if len(lost) > MAX_LOST_SHARE * max(len(previous), 1):
            problems.append(f"{len(lost)} of {len(previous)} models disappeared")
        for name in sorted(set(previous) & set(scores)):
            if abs(scores[name] - previous[name]) > MAX_MOVE:
                problems.append(f"{name} moved from {previous[name]} to {scores[name]}")
    if problems:
        raise RefreshError("; ".join(problems))


def document(scores: Dict[str, float], as_of: str) -> Dict[str, Any]:
    return {
        "source": "Epoch Capabilities Index, Epoch AI",
        "url": "https://epoch.ai/eci",
        "data_url": SOURCE_URL,
        "license": "CC BY 4.0, https://creativecommons.org/licenses/by/4.0/",
        "credit": "Epoch AI, 'Capabilities & benchmarking'. Published online at epoch.ai. "
                  "Values rounded to two decimals; models below 100 left out.",
        "as_of": as_of,
        "scores": dict(sorted(scores.items(), key=lambda kv: (-kv[1], kv[0]))),
    }


def describe(scores: Dict[str, float], previous: Dict[str, float]) -> str:
    """What changed, in quality_score points."""
    lines = [f"{len(scores)} models, {len(previous)} before."]
    for name in sorted(set(scores) | set(previous)):
        old, new = previous.get(name), scores.get(name)
        if old != new:
            shown = [f"{to_quality_score(v):g}" if v is not None else "none" for v in (old, new)]
            lines.append(f"- {name}: {shown[0]} -> {shown[1]}")
    if scores and max(scores.values()) >= NEAR_TOP:
        lines.append(f"WARNING: the best model is at {max(scores.values())}, and scores stop at 100 once the index "
                     "reaches 200. Choose a new scale in benchmark_service.to_quality_score.")
    return "\n".join(lines)


def fetch() -> str:
    import httpx  # local import: --from-file must not need it
    resp = httpx.get(SOURCE_URL, timeout=30.0, follow_redirects=True)
    resp.raise_for_status()
    return resp.text


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="rewrite the file (default: report only)")
    ap.add_argument("--out", type=Path, default=DEFAULT_SCORES_PATH, help="score file")
    ap.add_argument("--from-file", type=Path, default=None, help="read a saved CSV instead of downloading")
    ap.add_argument("--date", type=date.fromisoformat, default=None, help="date to stamp (default: today)")
    ap.add_argument("--force", action="store_true", help="accept large moves and many missing models")
    args = ap.parse_args(argv)

    try:
        previous = json.loads(args.out.read_text(encoding="utf-8"))["scores"] if args.out.exists() else {}
        scores = parse(args.from_file.read_text(encoding="utf-8") if args.from_file else fetch())
        validate(scores, previous, force=args.force)
    except Exception as exc:
        print(f"refresh skipped: {type(exc).__name__}: {exc}\nThe existing file was left untouched.")
        return 0

    print(describe(scores, previous))
    if scores == previous:
        print("No score changed.")
    elif args.apply:
        as_of = (args.date or datetime.now(UTC).date()).isoformat()
        args.out.write_text(json.dumps(document(scores, as_of), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
