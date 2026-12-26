#!/usr/bin/env python3
"""Build the weekly price update as one tested change, and list what a person must decide.

Until v1.105.x six jobs in .github/workflows/price-audit.yml each opened a pull request without
knowing about the others: a week's models were retired against today's registry copy while new ones
were picked up from last week's, so one of the six could fail its tests until another was merged.
Now the parts run here, in order, on one branch:

1. registry copy     download, trim and validate data/model_prices_snapshot.json
2. retired models    remove entries retired more than 30 days ago
3. new models        add new registry models and re-sync registry prices
4. price dates       re-date old prices the registry still matches
5. exchange rates    data/exchange_rates.json
6. quality scores    data/quality_scores.json

A part that fails is undone and named in the summary; the others go ahead. Parts 2 to 4 read the
registry copy from part 1, so they wait a week when it fails: dating a price today against an old
copy would be untrue. The full test suite then runs on the combined result. If it finds a failure
that develop does not already have, the smallest set of parts that causes it is left out.

    python scripts/weekly_price_update.py build --work /tmp/weekly      # commits locally, no network writes
    python scripts/weekly_price_update.py publish --work /tmp/weekly    # needs gh: opens the pull request

``build`` needs a clean checkout, because undoing a part resets the files. ``publish`` closes an
older weekly pull request only when the job opened it, nobody else added commits to it, and this
week's update covers every file in it.
"""
import argparse
import asyncio
import itertools
import json
import os
import re
import shutil
import subprocess  # nosec B404 - fixed argv, no shell
import sys
import time
from dataclasses import dataclass
from datetime import UTC, date as date_type, datetime
from fnmatch import fnmatch
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Set, Tuple

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS = ROOT / "scripts"
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(SCRIPTS))

REGISTRY_URL = "https://raw.githubusercontent.com/BerriAI/litellm/main/model_prices_and_context_window.json"
SNAPSHOT = "data/model_prices_snapshot.json"
SNAPSHOT_FIELDS = (
    "input_cost_per_token", "output_cost_per_token", "cache_read_input_token_cost", "max_input_tokens",
    "max_output_tokens", "supports_vision", "supports_function_calling", "litellm_provider", "mode",
    "deprecation_date",  # v1.74.0: retirement withholding works offline too
)
# Staged rollout: the five hosts added in v1.75.0, plus (v1.92.0) the makers Anthropic and Google.
# A maker's own list also holds aliases and previews: add MAKER_NAME_FILTERS in
# pickup_registry_models.py before adding another maker here.
PICKUP_PROVIDERS = "DeepInfra,Novita,Vercel AI Gateway,Nebius,Databricks,Anthropic,Google"
GRACE_DAYS = 30
LARGE_MOVE_PCT = 50.0
NEW_THIS_WEEK_DAYS = 7
MAX_ROWS = 15
MAX_BODY = 60_000  # GitHub refuses a pull request body over 65,536 characters

BOT_NAME = "github-actions[bot]"
BOT_EMAIL = "github-actions[bot]@users.noreply.github.com"
BRANCH_PREFIX = "ci/weekly-price-update-"
# Branches the job opened before it was combined; matched the same way when closing older changes.
OLD_PREFIXES = ("ci/refresh-price-snapshot-", "ci/refresh-exchange-rates-", "ci/refresh-quality-scores-",
                "ci/reconfirm-prices-", "ci/retire-models-", "ci/pickup-registry-models-")
ISSUE_LABEL = "price-drift"

PRICE_TESTS = ("tests/test_price_oracle.py", "tests/test_price_provenance.py")


@dataclass(frozen=True)
class Part:
    key: str  # also the name the orchestrator records
    title: str
    paths: Tuple[str, ...]
    guards: Tuple[str, ...]
    needs: Tuple[str, ...] = ()


PARTS = (
    Part("refresh-snapshot", "Registry copy", (SNAPSHOT,), PRICE_TESTS),
    Part("retire", "Retired models", ("src/services/*_pricing.py", "data/registry_models/*.json"),
         PRICE_TESTS + ("tests/test_pricing_integrity.py",), ("refresh-snapshot",)),
    Part("pickup", "New models and registry prices", ("data/registry_models/*.json",),
         PRICE_TESTS + ("tests/test_pricing_integrity.py", "tests/test_data_quality.py",
                        "tests/test_registry_pickup.py"), ("refresh-snapshot",)),
    Part("reconfirm", "Price dates", ("src/services/*_pricing.py",),
         PRICE_TESTS + ("tests/test_pricing_integrity.py",), ("refresh-snapshot",)),
    Part("refresh-exchange-rates", "Exchange rates", ("data/exchange_rates.json",), ("tests/test_currency.py",)),
    Part("refresh-quality-scores", "Quality scores", ("data/quality_scores.json",), ("tests/test_quality_scores.py",)),
)
BY_KEY = {p.key: p for p in PARTS}

# state -> what the orchestrator is told, and what the summary says
STATES = {
    "updated": ("success", "Updated"),
    "unchanged": ("success", "Nothing new"),
    "unavailable": ("skipped", "Not updated, old data kept"),
    "waiting": ("skipped", "Waits for next week"),
    "failed": ("failure", "Left out"),
}


class PartFailed(Exception):
    """The part's result must not be used."""


class SourceUnavailable(Exception):
    """The part's source gave nothing usable; the old file stays and the next run tries again."""


def trim_registry(raw: Dict[str, Any]) -> Dict[str, Any]:
    """The fields and models of the registry that the server uses."""
    return {
        key: {f: rec[f] for f in SNAPSHOT_FIELDS if f in rec}
        for key, rec in raw.items()
        if isinstance(rec, dict) and rec.get("mode") == "chat" and "input_cost_per_token" in rec
    }


def left_out_choices(changed: Sequence[str]) -> List[Tuple[str, ...]]:
    """Sets of parts to leave out, smallest first. A part never stays without the ones it needs."""
    out = []
    for size in range(1, len(changed)):
        for combo in itertools.combinations(changed, size):
            kept = [k for k in changed if k not in combo]
            if not any(need in combo for k in kept for need in BY_KEY[k].needs):
                out.append(combo)
    return out


def covers(files: Iterable[str], states: Dict[str, str]) -> bool:
    """Whether every file belongs to a part that worked this week."""
    patterns = [p for part in PARTS if states.get(part.key) in ("updated", "unchanged") for p in part.paths]
    files = list(files)
    return bool(files) and all(any(fnmatch(f, p) for p in patterns) for f in files)


# ---------------------------------------------------------------------------
# build
# ---------------------------------------------------------------------------

class Build:
    def __init__(self, work: Path, today: str, registry: Optional[Path] = None, root: Path = ROOT,
                 minutes: float = 45.0):
        self.root, self.work, self.today = root, work, today
        self.given_registry = registry
        self.registry = work / "registry.json"
        self.deadline = time.monotonic() + minutes * 60
        self.states: Dict[str, str] = {}
        self.reasons: Dict[str, str] = {}
        self.reports: Dict[str, str] = {}
        self.known: Set[str] = set()   # tests develop already fails
        self.flaky: Set[str] = set()   # tests that failed once and passed when run again
        self.tests_line = "Not run: nothing changed."

    # -- plumbing ----------------------------------------------------------

    def git(self, *args: str) -> str:
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True,  # nosec
                              text=True).stdout

    def script(self, name: str, *args: str, timeout: int = 600) -> str:
        """Run one of the part scripts; its stdout, or PartFailed with the last line of its error."""
        try:
            proc = subprocess.run([sys.executable, f"scripts/{name}", *args], cwd=self.root,  # nosec
                                  capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired:
            raise PartFailed(f"{name} did not finish within {timeout} seconds")
        sys.stderr.write(proc.stderr)
        if proc.returncode != 0:
            tail = [line for line in (proc.stderr + "\n" + proc.stdout).splitlines() if line.strip()]
            raise PartFailed(f"{name} stopped with an error: {tail[-1] if tail else proc.returncode}")
        return proc.stdout

    def dirty(self) -> List[str]:
        lines = self.git("status", "--porcelain", "--untracked-files=all", "--no-renames").splitlines()
        return [line[3:].strip('"') for line in lines]

    def undo(self) -> None:
        """Back to the last commit. Safe because build() refuses to start on a checkout with changes."""
        self.git("reset", "-q", "--hard", "HEAD")
        self.git("clean", "-fdq")

    def failures(self, targets: Iterable[str]) -> Set[str]:
        """Run pytest on *targets* and return the ids of the failing tests."""
        cache = self.work / "pytest-cache"
        shutil.rmtree(cache, ignore_errors=True)
        proc = subprocess.run([sys.executable, "-m", "pytest", *targets, "-q", "--tb=short",  # nosec
                               "-o", f"cache_dir={cache}"], cwd=self.root, capture_output=True, text=True, timeout=2400)
        print(proc.stdout[-6000:], file=sys.stderr)
        summary = [line for line in proc.stdout.splitlines() if re.search(r"\d+ (passed|failed|error)", line)]
        self.last_summary = summary[-1].strip("= ") if summary else ""
        if proc.returncode == 0:
            return set()
        last = cache / "v" / "cache" / "lastfailed"
        failed = set(json.loads(last.read_text(encoding="utf-8"))) if last.exists() else set()
        if not failed:
            raise RuntimeError(f"pytest stopped with status {proc.returncode}: {proc.stdout[-500:]}")
        return failed

    # -- the parts ---------------------------------------------------------

    def fetch_registry(self) -> Dict[str, Any]:
        if self.given_registry:
            shutil.copyfile(self.given_registry, self.registry)
        elif not self.registry.exists():
            import httpx
            resp = httpx.get(REGISTRY_URL, timeout=60.0, follow_redirects=True)
            resp.raise_for_status()
            self.registry.write_bytes(resp.content)
        return json.loads(self.registry.read_text(encoding="utf-8"))

    def run_part(self, key: str) -> str:
        """Write the part's files and return its report."""
        report = str(self.work / f"{key}.json")
        if key == "refresh-snapshot":
            target, before = self.root / SNAPSHOT, self.work / "snapshot_before.json"
            shutil.copyfile(target, before)
            try:
                trimmed = trim_registry(self.fetch_registry())
            except Exception as exc:
                self.registry.unlink(missing_ok=True)
                raise PartFailed(f"the price registry could not be read: {type(exc).__name__}: {exc}")
            target.write_text(json.dumps(trimmed, separators=(",", ":"), sort_keys=True), encoding="utf-8")
            proc = subprocess.run([sys.executable, "scripts/validate_price_snapshot.py", SNAPSHOT,  # nosec
                                   "--baseline", str(before)], cwd=self.root, capture_output=True, text=True)
            if proc.returncode != 0:
                reasons = [line.strip(" -") for line in proc.stdout.splitlines() if line.startswith("  - ")]
                raise PartFailed("the new registry copy was refused: " + ("; ".join(reasons) or proc.stdout[:300]))
            return proc.stdout
        if key == "retire":
            return self.script("retire_models.py", "--apply", "--markdown", "--snapshot-only",
                               "--grace-days", str(GRACE_DAYS), "--today", self.today, "--report", report)
        if key == "pickup":
            return self.script("pickup_registry_models.py", "--apply", "--markdown", "--snapshot-only",
                               "--providers", PICKUP_PROVIDERS, "--date", self.today, "--report", report)
        if key == "reconfirm":
            return self.script("reconfirm_stale_prices.py", "--apply", "--snapshot-only",
                               "--date", self.today, "--report", report)
        name = {"refresh-exchange-rates": "refresh_exchange_rates.py",
                "refresh-quality-scores": "refresh_quality_scores.py"}[key]
        out = self.script(name, "--apply")
        if out.startswith("refresh skipped:"):
            raise SourceUnavailable(out.splitlines()[0].split(":", 1)[1].strip())
        return out

    def do_part(self, part: Part, saved: Optional[Path] = None, guard: bool = True) -> None:
        """Run one part and commit it, or undo it and say why."""
        blocked = [n for n in part.needs if self.states.get(n) not in ("updated", "unchanged")]
        if blocked:
            self.states[part.key] = "waiting"
            self.reasons[part.key] = f"It reads the {BY_KEY[blocked[0]].title.lower()}, which was not updated this week."
            return
        self.reasons.pop(part.key, None)
        try:
            if saved is not None:
                shutil.copyfile(saved, self.root / part.paths[0])
            else:
                self.reports[part.key] = self.run_part(part.key)
            changed = self.dirty()
            stray = [f for f in changed if not any(fnmatch(f, p) for p in part.paths)]
            if stray:
                raise PartFailed("it changed files it should not touch: " + ", ".join(stray[:5]))
            if not changed:
                self.states[part.key] = "unchanged"
                return
            if guard:
                failed = self.failures(part.guards)
                if failed:
                    raise PartFailed("its own tests failed: " + _names(failed))
        except (PartFailed, SourceUnavailable) as exc:
            self.undo()
            self.states[part.key] = "failed" if isinstance(exc, PartFailed) else "unavailable"
            self.reasons[part.key] = _one_line(str(exc))
            (self.work / f"{part.key}.json").unlink(missing_ok=True)
            return
        if len(part.paths) == 1 and "*" not in part.paths[0]:
            shutil.copyfile(self.root / part.paths[0], self.work / f"{part.key}.saved")
        self.git("add", "-A", "--", *changed)
        self.git("-c", f"user.name={BOT_NAME}", "-c", f"user.email={BOT_EMAIL}", "commit", "-q", "--no-verify",
                 "-m", f"chore(pricing): weekly update, {part.title.lower()}")
        self.states[part.key] = "updated"

    # -- the whole ---------------------------------------------------------

    def new_failures(self, failed: Set[str]) -> Set[str]:
        """The failures this update causes: not a one-off, and not already on develop."""
        if not failed:
            return set()
        files = sorted({f.split("::")[0] for f in failed})
        confirmed = self.failures(files)
        self.flaky |= failed - confirmed
        if not confirmed:
            return set()
        here = self.git("rev-parse", "HEAD").strip()
        self.git("checkout", "-q", "--detach", self.base)
        try:
            on_develop = self.failures(files)
        finally:
            self.git("checkout", "-q", "--detach", here)
        self.known |= confirmed & on_develop
        return confirmed - on_develop

    def rebuild_without(self, out: Sequence[str], changed: Sequence[str], why: str) -> None:
        self.git("checkout", "-q", "--detach", self.base)
        for part in PARTS:
            if part.key in out:
                self.states[part.key], self.reasons[part.key] = "failed", why
                (self.work / f"{part.key}.json").unlink(missing_ok=True)
            elif part.key in changed:
                saved = self.work / f"{part.key}.saved"
                self.do_part(part, saved=saved if saved.exists() else None, guard=False)

    def leave_out(self, changed: Sequence[str], broken: Set[str]) -> bool:
        """Rebuild without the smallest set of parts that lets every test pass; False if there is none."""
        for out in left_out_choices(changed):
            if time.monotonic() > self.deadline:
                return False
            self.rebuild_without(out, changed, "the full test suite fails with it: " + _names(broken))
            if self.failures(sorted({f.split("::")[0] for f in broken})) - self.known:
                continue
            more = self.new_failures(self.failures(["tests/"]))
            if not more:
                return True
            broken |= more
        return False

    def test_together(self) -> None:
        """Full suite on the combined update; leave out the smallest set of parts that breaks it."""
        changed = [p.key for p in PARTS if self.states[p.key] == "updated"]
        if not changed:
            return
        broken = self.new_failures(self.failures(["tests/"]))
        if broken and not self.leave_out(changed, broken):
            self.rebuild_without(changed, changed, "the full test suite fails, and leaving out a part did not help")
            self.tests_line = "Failed, so nothing is offered this week: " + _names(broken)
            return
        self.tests_line = f"The full test suite passed on the combined update ({self.last_summary})."
        if self.known or self.flaky:
            self.tests_line = "The full test suite found nothing that this update causes."
        if self.known:
            self.tests_line += f" Already failing on develop without it: {_names(self.known)}."
        if self.flaky:
            self.tests_line += f" Failed once and passed when run again: {_names(self.flaky)}."

    def run(self) -> Dict[str, Any]:
        if self.dirty():
            raise SystemExit("build needs a clean checkout: commit or put away your changes first")
        if self.work.resolve().is_relative_to(self.root.resolve()):
            raise SystemExit("--work must be outside the repository")
        self.work.mkdir(parents=True, exist_ok=True)
        self.base = self.git("rev-parse", "HEAD").strip()
        self.git("checkout", "-q", "--detach")
        for part in PARTS:
            self.do_part(part)
        self.test_together()

        judgment, checks = self.judge()
        jobs = {key: STATES[state][0] for key, state in self.states.items()}
        jobs.update(checks)
        result = {
            "date": self.today,
            "base": self.base,
            "head": self.git("rev-parse", "HEAD").strip(),
            "parts": self.states,
            "reasons": self.reasons,
            "files": self.git("diff", "--name-only", self.base, "HEAD").split(),
            "tests": self.tests_line,
            "jobs": jobs,
            "judgment_count": count_judgment(judgment),
        }
        (self.work / "judgment.md").write_text(render_judgment(judgment), encoding="utf-8")
        (self.work / "summary.md").write_text(render_body(result, judgment, self.reports), encoding="utf-8")
        (self.work / "body.md").write_text(render_body(result, judgment, self.reports, MAX_BODY), encoding="utf-8")
        (self.work / "result.json").write_text(json.dumps(result, indent=1), encoding="utf-8")
        return result

    def judge(self) -> Tuple[Dict[str, Any], Dict[str, str]]:
        """What a person must decide, read from the finished update in a fresh process."""
        out = self.work / "judge.json"
        out.unlink(missing_ok=True)
        args = ["judge", "--work", str(self.work), "--date", self.today]
        try:
            self.script("weekly_price_update.py", *args)
            data = json.loads(out.read_text(encoding="utf-8"))
        except (PartFailed, OSError, ValueError) as exc:
            data = {"errors": {"audit": _one_line(str(exc)), "newest-models": "it did not run"}}
        errors = data.get("errors", {})
        checks = {"audit": "failure" if "audit" in errors else "success",
                  "newest-models": "failure" if "newest-models" in errors or data.get("missing_newest") else "success"}
        return data, checks


def _load_json(path: Path) -> Dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}


def move_pct(old: Optional[float], new: Optional[float]) -> float:
    if not old:
        return 0.0 if not new else 100.0
    return abs((new or 0.0) - old) / old * 100.0


def large_moves(pickup_report: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Registry prices that moved so much that someone should read the provider's page."""
    rows = []
    for plan in pickup_report.get("providers", []):
        for c in plan.get("changes", []):
            pct = max(move_pct(c["old_input_per_1k"], c["new_input_per_1k"]),
                      move_pct(c["old_output_per_1k"], c["new_output_per_1k"]))
            if pct >= LARGE_MOVE_PCT:
                rows.append({**c, "pct": pct})
    return sorted(rows, key=lambda r: -r["pct"])


def judge(work: Path, today: str) -> Dict[str, Any]:
    """Collect the open questions from the catalogue as it stands after the update."""
    from src.models.pricing import PRICE_STALE_AFTER_DAYS
    data: Dict[str, Any] = {"errors": {}}
    try:
        import reconfirm_stale_prices
        from mcp.tools.check_price_drift import CheckPriceDriftTool
        from src.services.price_oracle import get_price_oracle
        get_price_oracle().load_from_dict(json.loads((ROOT / SNAPSHOT).read_text(encoding="utf-8")), SNAPSHOT)
        drift = asyncio.run(CheckPriceDriftTool().execute({"limit": 200}))
        if not drift.get("success"):
            raise RuntimeError(drift.get("error"))
        data["drift"] = drift["findings"]
        reconfirmable, left = asyncio.run(reconfirm_stale_prices.classify(5.0, snapshot_only=True))
        old = [r for r in reconfirmable + left if r.get("price_as_of")]
        limit = PRICE_STALE_AFTER_DAYS + NEW_THIS_WEEK_DAYS
        for row in old:
            row["age"] = (date_type.fromisoformat(today) - date_type.fromisoformat(row["price_as_of"])).days
        data["old_new"] = [r for r in old if r["age"] <= limit]
        data["old_waiting"] = [r for r in old if r["age"] > limit]
    except Exception as exc:
        data["errors"]["audit"] = _one_line(f"{type(exc).__name__}: {exc}")
    try:
        import check_newest_models
        registry = work / "registry.json"
        newest = check_newest_models.run(registry=str(registry) if registry.exists() else None, date=today)
        data["missing_newest"] = [{"provider": m, "model": n} for m, names in newest["missing"].items() for n in names]
        data["newest_report"] = check_newest_models.render(newest, markdown=True)
    except Exception as exc:
        data["errors"]["newest-models"] = _one_line(f"{type(exc).__name__}: {exc}")
    data["moves"] = large_moves(_load_json(work / "pickup.json"))
    data["by_hand"] = [r for r in _load_json(work / "retire.json").get("retired", []) if r.get("skipped")]
    return data


# ---------------------------------------------------------------------------
# Wording
# ---------------------------------------------------------------------------

def _one_line(text: str, limit: int = 300) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _names(tests: Iterable[str]) -> str:
    names = sorted(tests)
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")


def _md(text: Any) -> str:
    """Text from the registry or an error, shown as text: no table break, no link, nobody mentioned."""
    from pickup_registry_models import _md as escape
    return escape(text).replace("@", "@\u200b")


def _code(text: Any) -> str:
    from pickup_registry_models import _code as span
    return span(text)


def _money(inp: Optional[float], out: Optional[float]) -> str:
    return f"${inp or 0:.4g} in, ${out or 0:.4g} out"


JUDGMENT_KEYS = ("drift", "moves", "old_new", "missing_newest", "by_hand")


def count_judgment(data: Dict[str, Any]) -> int:
    return sum(len(data.get(k, [])) for k in JUDGMENT_KEYS)


def _table(title: str, note: str, head: Sequence[str], rows: Sequence[Sequence[Any]]) -> List[str]:
    if not rows:
        return []
    out = [f"**{title} ({len(rows)}).** {note}", "", "| " + " | ".join(head) + " |", "|" + "---|" * len(head)]
    show = [_code if name == "Model" else _md for name in head]
    out += ["| " + " | ".join(f(c) for f, c in zip(show, row)) + " |" for row in rows[:MAX_ROWS]]
    if len(rows) > MAX_ROWS:
        out.append(f"\n…and {len(rows) - MAX_ROWS} more.")
    return out + [""]


def render_judgment(data: Dict[str, Any]) -> str:
    n = count_judgment(data)
    out = [f"## Prices that need your judgment ({n} new)", ""]
    if "audit" in data.get("errors", {}):
        out += [f"This list is not complete, because the check stopped: {_md(data['errors']['audit'])}", ""]
    elif not n:
        out += ["Nothing new this week.", ""]
    out += _table("Not shown to customers, because we and the registry disagree",
                  "Read the provider's page, then correct the price by hand. Prices are per 1 million tokens.",
                  ("Provider", "Model", "Ours", "Registry"),
                  [(f["provider"], f["model_name"],
                    _money(f["our_input_cost_per_1m_usd"], f.get("our_output_cost_per_1m_usd")),
                    _money(f["registry_input_cost_per_1m_usd"], f.get("registry_output_cost_per_1m_usd")))
                   for f in data.get("drift", [])])
    out += _table(f"Moved by {LARGE_MOVE_PCT:.0f}% or more in this change",
                  "Read the provider's page before you merge. Prices are per 1 million tokens.",
                  ("Provider", "Model", "Before", "After"),
                  [(m["provider"], m["model"],
                    _money((m["old_input_per_1k"] or 0) * 1000, (m["old_output_per_1k"] or 0) * 1000),
                    _money((m["new_input_per_1k"] or 0) * 1000, (m["new_output_per_1k"] or 0) * 1000))
                   for m in data.get("moves", [])])
    out += _table("Newly over 90 days old, and the registry cannot confirm them",
                  "Read the provider's page, then correct or re-date the price by hand.",
                  ("Provider", "Model", "Ours", "Last confirmed"),
                  [(r["provider"], r["model"], _money(r["ours_in"], r["ours_out"]), r["price_as_of"])
                   for r in data.get("old_new", [])])
    out += _table("A maker's newest model is still not listed",
                  "The update could not add it. The run's log says why it was skipped.",
                  ("Maker", "Model"), [(r["provider"], r["model"]) for r in data.get("missing_newest", [])])
    out += _table("Retired by the provider, but must be removed by hand",
                  "The script could not find the entry safely.",
                  ("Provider", "Model", "Retired on"),
                  [(r["provider"], r["model"], r["deprecation_date"]) for r in data.get("by_hand", [])])
    waiting = data.get("old_waiting", [])
    if waiting:
        out += [f"Another {len(waiting)} prices have been over 90 days old for longer than a week. "
                "They are listed under Older prices in the weekly change.", ""]
    return "\n".join(out)


def _details(title: str, text: str) -> str:
    return f"<details><summary>{title}</summary>\n\n{text.strip()}\n\n</details>"


def render_body(result: Dict[str, Any], judgment: Dict[str, Any], reports: Dict[str, str],
                limit: Optional[int] = None) -> str:
    """The pull request body: decisions first, reports folded away. Cut to *limit* characters."""
    out = [render_judgment(judgment), "## What this change holds", "", "| Part | This week | Why |", "|---|---|---|"]
    for part in PARTS:
        state = result["parts"][part.key]
        out.append(f"| {part.title} | {STATES[state][1]} | {_md(result['reasons'].get(part.key, ''))} |")
    out += ["", "## Tests", "", _md(result["tests"]), "",
            "Merging this does not release it: the prices reach the live server with the next release.", ""]
    text = "\n".join(out)

    waiting: Dict[str, List[str]] = {}
    for r in judgment.get("old_waiting", []):
        waiting.setdefault(r["provider"], []).append(r["model"])
    folded = []
    if waiting:
        folded.append(("Older prices", "\n".join(f"- **{p}** ({len(m)}): " + ", ".join(_code(x) for x in sorted(m))
                                                 for p, m in sorted(waiting.items()))))
    if judgment.get("newest_report"):
        folded.append(("Newest models", judgment["newest_report"]))
    folded += [(BY_KEY[k].title, r) for k, r in reports.items()
               if r.strip() and result["parts"][k] in ("updated", "unchanged")]
    room = (limit - len(text) - 400) // max(len(folded), 1) - 100 if limit else None
    for title, report in folded:
        if room is not None and len(report) > room:
            report = report[: max(room, 0)].rsplit("\n", 1)[0] + "\n\nCut here. The run's summary has all of it."
        text += "\n" + _details(title, report) + "\n"
    return text


# ---------------------------------------------------------------------------
# publish
# ---------------------------------------------------------------------------

def gh(*args: str, check: bool = True) -> str:
    proc = subprocess.run(["gh", *args], cwd=ROOT, capture_output=True, text=True)  # nosec
    if proc.returncode != 0:
        print(f"gh {args[0]} {args[1]}: {proc.stderr.strip()}", file=sys.stderr)
        if check:
            raise RuntimeError(f"gh {args[0]} {args[1]} failed: {_one_line(proc.stderr)}")
    return proc.stdout.strip()


def close_older(new_url: str, new_branch: str, states: Dict[str, str]) -> List[str]:
    """Close the job's own older pull requests that this one replaces -> what was done, one line each."""
    notes = []
    listed = json.loads(gh("pr", "list", "--base", "develop", "--state", "open", "--limit", "200", "--json",
                           "number,headRefName,author,isCrossRepository"))
    for pr in listed:
        branch = pr["headRefName"]
        if branch == new_branch or not branch.startswith((BRANCH_PREFIX,) + OLD_PREFIXES):
            continue
        if pr["isCrossRepository"] or pr["author"]["login"] not in ("app/github-actions", BOT_NAME):
            continue
        number = str(pr["number"])
        detail = json.loads(gh("pr", "view", number, "--json", "files,commits"))
        people = {a.get("email") for c in detail["commits"] for a in c["authors"]} - {BOT_EMAIL}
        files = [f["path"] for f in detail["files"]]
        if people:
            notes.append(f"Left #{number} open: someone added commits to it.")
        elif len(files) >= 100 or not covers(files, states):
            notes.append(f"Left #{number} open: it holds a part that was not updated this week.")
        else:
            gh("pr", "close", number, "--delete-branch", "--comment", f"Replaced by this week's update: {new_url}")
            notes.append(f"Closed #{number}, replaced by this week's update.")
    return notes


def report_judgment(text: str, url: Optional[str]) -> None:
    """One comment a week on one rolling issue, only when something needs a decision."""
    if url:
        text += f"\nThis week's change: {url}\n"
    gh("label", "create", ISSUE_LABEL, "--description", "Prices that need a person's judgment",
       "--color", "D93F0B", "--force", check=False)
    existing = gh("issue", "list", "--state", "open", "--label", ISSUE_LABEL, "--json", "number",
                  "--jq", ".[0].number // empty", check=False)
    if existing:
        gh("issue", "comment", existing, "--body", text)
    else:
        gh("issue", "create", "--title", "Prices that need your judgment", "--label", ISSUE_LABEL, "--body", text)


def publish(work: Path, run_id: str) -> List[str]:
    result = _load_json(work / "result.json")
    notes, url = [], None
    if result["files"]:
        branch = f"{BRANCH_PREFIX}{result['date'].replace('-', '')}-{run_id}"
        subprocess.run(["git", "push", "-q", "origin", f"{result['head']}:refs/heads/{branch}"],  # nosec
                       cwd=ROOT, check=True)
        try:
            url = gh("pr", "create", "--base", "develop", "--head", branch, "--body-file", str(work / "body.md"),
                     "--title", f"chore(pricing): weekly price update {result['date']}").splitlines()[-1]
        except RuntimeError as exc:
            raise SystemExit(f"The branch {branch} was pushed, but its pull request was not opened. Open it by hand. "
                             f"{exc}")
        notes.append(f"Opened {url}")
        # GitHub starts no checks for a pull request opened with GITHUB_TOKEN, but it does run a workflow
        # started this way. On any branch but master that is the five gates without the deploy.
        gh("workflow", "run", "ci-cd.yml", "--ref", branch, check=False)
        notes += close_older(url, branch, result["parts"])
    else:
        notes.append("Nothing changed, so there is no pull request this week.")
    if result["judgment_count"]:
        report_judgment((work / "judgment.md").read_text(encoding="utf-8"), url)
    return notes


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------

def _append(env: str, text: str) -> None:
    if os.environ.get(env):
        with open(os.environ[env], "a", encoding="utf-8") as fh:
            fh.write(text + "\n")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("build", "judge", "publish"))
    ap.add_argument("--work", type=Path, required=True, help="folder outside the repository for reports")
    ap.add_argument("--date", default=datetime.now(UTC).date().isoformat(), help="date to stamp (default: today UTC)")
    ap.add_argument("--registry", type=Path, default=None, help="build: a saved registry download, no network")
    ap.add_argument("--run-id", default=datetime.now(UTC).strftime("%H%M%S"), help="publish: ends the branch name")
    args = ap.parse_args(argv)

    if args.command == "judge":
        (args.work / "judge.json").write_text(json.dumps(judge(args.work, args.date), default=str), encoding="utf-8")
    elif args.command == "build":
        result = Build(args.work, args.date, args.registry).run()
        _append("GITHUB_OUTPUT", "jobs=" + json.dumps(result["jobs"], separators=(",", ":")))
        _append("GITHUB_OUTPUT", "failed=" + ",".join(sorted(k for k, v in result["jobs"].items() if v == "failure")))
        summary = (args.work / "summary.md").read_text(encoding="utf-8")
        _append("GITHUB_STEP_SUMMARY", summary[:900_000])  # GitHub's limit is 1 MiB
        print(json.dumps(result, indent=1))
    else:
        notes = publish(args.work, args.run_id)
        _append("GITHUB_STEP_SUMMARY", "\n".join(f"- {n}" for n in notes))
        print("\n".join(notes))
    return 0


if __name__ == "__main__":
    sys.exit(main())
