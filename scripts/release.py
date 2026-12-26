#!/usr/bin/env python3
"""Take one change from an open pull request to the live server, stopping for a typed yes before each merge.

    python scripts/release.py CHANGE VERSION ["one-line note"]

    python scripts/release.py 123 1.2.3 "Prices link to each provider's own page"
    python scripts/release.py 123 1.2.3 --dry-run     # read and report only, change nothing

What it does, in order:
  1. Fills in the version pages on the change's branch, if they do not carry VERSION yet (typed yes first).
  2. Waits for the checks, then STOPS: merge the change into develop?
  3. Opens the release change (develop's content on top of master) and waits for its checks.
  4. STOPS again: merge into master? That merge deploys, and publishes to npm when its number changed.
  5. Watches the deploy, checks the live version, the GitHub release, npm and the MCP Registry.
  6. Prints one summary that ends in PASS or in what went wrong.

Safe to run again with the same words: it reads where the release is and carries on from there.

A yes counts only when it is typed at the question. There is no option to give it beforehand, and when
no one can type (a pipe, a scheduled job, an assistant's shell) the script stops at the question, exit 3.

Needs git, Python 3.9+ and GitHub's command-line tool `gh`, signed in. It never sees a key: git and gh use
their own sign-in. It never checks out a branch, so uncommitted work in your folder is left alone.

Exit codes: 0 live and checked, or dry run finished; 1 something is wrong; 3 waiting for a yes;
4 still waiting for GitHub when the time ran out.
"""
from __future__ import annotations

import argparse
import datetime as dt
import html
import json
import os
import re
import subprocess  # nosec B404 - runs git and gh with fixed argument lists, never a shell
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Callable, Dict, List, Optional

PROJECT_ROOT = Path(__file__).resolve().parent.parent
REPO = "skakumanu/llm-pricing-mcp-server"
HEALTH_URL = "https://llm-pricing-api.fly.dev/health"
REGISTRY_URL = "https://registry.modelcontextprotocol.io/v0.1/servers"
NPM_DIR = "npm/llm-pricing-mcp"

# The jobs deploy_fly waits for in .github/workflows/ci-cd.yml (tests/test_release_script.py pins the list).
GATES = ("test", "lint", "osv_scan", "security", "secret_scan")

INIT, PACKAGE, ARCHITECTURE = "src/__init__.py", "package.json", "docs/ARCHITECTURE.md"
WHATS_NEW, SERVER_JSON = "static/whats-new/index.html", "server.json"
NPM_PACKAGE = f"{NPM_DIR}/package.json"

# Where the release number is written: path -> pattern whose first group is the number.
VERSION_PATTERNS = {
    INIT: r'^__version__ = "(\d+\.\d+\.\d+)"',
    PACKAGE: r'^  "version": "(\d+\.\d+\.\d+)"',
    ARCHITECTURE: r"^\*\*Version\*\*: v(\d+\.\d+\.\d+) \| \*\*Last updated\*\*: \d{4}-\d\d-\d\d",
    WHATS_NEW: r'^  <!-- v(\d+\.\d+\.\d+) -->\r?\n  <div class="release latest">',
}
KINDS = {"feature": ("Feature", "Added"), "fix": ("Fix", "Fixed"), "docs": ("Docs", "Changed")}

EXIT_PROBLEM, EXIT_NEEDS_YES, EXIT_STILL_WAITING = 1, 3, 4


class Halt(Exception):
    """End the run with a plain message."""

    def __init__(self, message: str, code: int = EXIT_PROBLEM):
        super().__init__(message)
        self.code = code


class NotFound(Exception):
    pass


def version_key(version: str):
    return tuple(int(part) for part in version.split("."))


# --- the outside world, kept in small pieces so the tests can replace them -------------------------------

class Git:
    def __init__(self, root: Path = PROJECT_ROOT):
        self.root = root

    def run(self, *args: str, data: Optional[bytes] = None, env: Optional[Dict[str, str]] = None) -> str:
        return self.raw(*args, data=data, env=env).decode("utf-8", "replace").strip()

    def raw(self, *args: str, data: Optional[bytes] = None, env: Optional[Dict[str, str]] = None) -> bytes:
        proc = subprocess.run(["git", *args], cwd=self.root, input=data, capture_output=True,  # nosec
                              env={**os.environ, **(env or {})})
        if proc.returncode:
            reason = re.sub(r"://[^/@\s]+@", "://", proc.stderr.decode("utf-8", "replace").strip())   # no sign-in
            raise Halt(f"git {args[0]} failed: {reason}")
        return proc.stdout

    def fetch(self, *branches: str) -> None:
        self.run("fetch", "--quiet", "origin", *[f"+refs/heads/{b}:refs/remotes/origin/{b}" for b in branches])

    def sha(self, ref: str) -> str:
        return self.run("rev-parse", "--verify", f"{ref}^{{commit}}")

    def tree(self, ref: str) -> str:
        return self.run("rev-parse", "--verify", f"{ref}^{{tree}}")

    def file(self, ref: str, path: str) -> bytes:
        return self.raw("show", f"{ref}:{path}")

    def remote_branch(self, branch: str) -> Optional[str]:
        out = self.run("ls-remote", "origin", f"refs/heads/{branch}")
        return out.split()[0] if out else None

    def commit_files(self, parent: str, files: Dict[str, bytes], message: str) -> str:
        """A commit on `parent` with these files replaced, made without touching the working folder."""
        with tempfile.TemporaryDirectory() as tmp:
            env = {"GIT_INDEX_FILE": str(Path(tmp) / "index")}
            self.run("read-tree", parent, env=env)
            for path, content in files.items():
                blob = self.run("hash-object", "-w", "--stdin", data=content)
                self.run("update-index", "--cacheinfo", f"100644,{blob},{path}", env=env)
            tree = self.run("write-tree", env=env)
        return self.commit_tree(tree, parent, message)

    def commit_tree(self, tree: str, parent: str, message: str) -> str:
        return self.run("commit-tree", tree, "-p", parent, "-F", "-", data=message.encode("utf-8"))

    def push(self, commit: str, branch: str) -> None:
        self.run("push", "--quiet", "origin", f"{commit}:refs/heads/{branch}")   # never forced


class GitHub:
    """GitHub's REST API through `gh api`, which holds the sign-in."""

    def __init__(self, sleep: Callable[[float], None] = time.sleep):
        self.sleep = sleep

    def _call(self, method: str, path: str, body: Optional[dict]):
        args = ["gh", "api", "-X", method, f"repos/{REPO}/{path}"]
        if body is not None:
            args += ["--input", "-"]
        proc = subprocess.run(args, capture_output=True,  # nosec
                              input=json.dumps(body).encode("utf-8") if body is not None else None)
        out, err = proc.stdout.decode("utf-8", "replace"), proc.stderr.decode("utf-8", "replace")
        if proc.returncode == 0:
            return json.loads(out) if out.strip() else {}
        if "HTTP 404" in err:
            raise NotFound(path)
        reason = err.strip().splitlines()[-1] if err.strip() else "no reason given"
        raise Halt(f"GitHub said no to {method} {path}: {reason}")

    def get(self, path: str):
        for attempt in range(4):
            try:
                return self._call("GET", path, None)
            except Halt:   # a dropped connection should not end a long wait
                if attempt == 3:
                    raise
                self.sleep(5)

    def post(self, path: str, body: dict):
        return self._call("POST", path, body)

    def put(self, path: str, body: dict):
        return self._call("PUT", path, body)


def read_json(url: str) -> Optional[dict]:
    """The page as JSON, {} when it does not exist (404), None when it could not be read."""
    try:
        with urllib.request.urlopen(url, timeout=15) as resp:  # nosec B310 - fixed https addresses
            return json.load(resp)
    except urllib.error.HTTPError as exc:
        return {} if exc.code == 404 else None
    except (OSError, ValueError):
        return None


def typed_answer(question: str) -> Optional[str]:
    """What the person types now, or None when nobody can type. Keys pressed earlier are thrown away."""
    if not (sys.stdin and sys.stdin.isatty()):
        return None
    try:
        import msvcrt  # Windows
        while msvcrt.kbhit():
            msvcrt.getwch()
    except ImportError:
        import termios
        termios.tcflush(sys.stdin, termios.TCIFLUSH)
    try:
        return input(question)
    except EOFError:
        return None


# --- the version pages ------------------------------------------------------------------------------------

def find_version(path: str, content: bytes) -> str:
    found = re.findall(VERSION_PATTERNS[path], content.decode("utf-8"), flags=re.M)
    if len(found) != 1:
        raise Halt(f"{path}: expected the version number once, found it {len(found)} times.")
    return found[0]


def whats_new_entry(version: str, note: str, details: List[str], kind: str, today: dt.date) -> str:
    label, section = KINDS[kind]
    lines = [
        f"  <!-- v{version} -->",
        '  <div class="release latest">',
        '    <div class="release-dot"></div>',
        '    <div class="release-header">',
        f'      <span class="version-badge">v{version}</span>',
        f'      <span class="release-date">{today:%b} {today.day}, {today.year}</span>',
        f'      <span class="release-tag tag-{kind}">{label}</span>',
        "    </div>",
        '    <div class="release-body">',
        f'      <div class="release-title">{html.escape(note, quote=False)}</div>',
    ]
    if details:
        lines += [f'      <div class="section-label">{section}</div>', '      <ul class="change-list">']
        lines += [f"        <li>{html.escape(d, quote=False)}</li>" for d in details]
        lines += ["      </ul>"]
    return "\n".join(lines + ["    </div>", "  </div>", "", ""])


def fill_pages(pages: Dict[str, bytes], version: str, note: str, details: List[str], kind: str,
               today: dt.date, npm_changed: bool) -> Dict[str, bytes]:
    """The version pages that need a new content to carry `version`."""
    out = {}
    for path in VERSION_PATTERNS:
        old = find_version(path, pages[path])
        if old == version:
            continue
        text = pages[path].decode("utf-8")
        match = re.search(VERSION_PATTERNS[path], text, flags=re.M)
        if path == WHATS_NEW:
            entry = whats_new_entry(version, note, details, kind, today)
            if "\r\n" in match.group(0):
                entry = entry.replace("\n", "\r\n")
            new = entry + match.group(0).replace("release latest", "release")
        elif path == ARCHITECTURE:
            new = f"**Version**: v{version} | **Last updated**: {today.isoformat()}"
        else:
            new = match.group(0).replace(old, version)
        out[path] = (text[:match.start()] + new + text[match.end():]).encode("utf-8")
    if npm_changed:   # the MCP Registry takes a new npm number only under a new number of its own
        text = pages[SERVER_JSON].decode("utf-8")
        new_text, count = re.subn(r'^(  "version": ")\d+\.\d+\.\d+(")', rf"\g<1>{version}\g<2>", text,
                                  count=1, flags=re.M)
        if count != 1:
            raise Halt(f"{SERVER_JSON}: could not find the version number.")
        if new_text != text:
            out[SERVER_JSON] = new_text.encode("utf-8")
    return out


# --- the release ------------------------------------------------------------------------------------------

class Release:
    def __init__(self, change: int, version: str, note: str = "", details: Optional[List[str]] = None,
                 kind: str = "", dry_run: bool = False, wait_minutes: float = 45, git=None, github=None,
                 answer: Callable[[str], Optional[str]] = typed_answer,
                 fetch_json: Callable[[str], Optional[dict]] = read_json,
                 sleep: Callable[[float], None] = time.sleep, clock: Callable[[], float] = time.monotonic,
                 today: Optional[dt.date] = None, say: Callable[[str], None] = print):
        self.change, self.version, self.note = change, version, note.strip()
        self.details, self.dry_run = details or [], dry_run
        self.kind = kind or ("fix" if version_key(version)[2] else "feature")
        self.wait_seconds = wait_minutes * 60
        self.git, self.github = git or Git(), github or GitHub()
        self.answer, self.fetch_json, self.sleep, self.clock = answer, fetch_json, sleep, clock
        self.today, self.say = today or dt.date.today(), say
        self.branch = f"release/promote-develop-v{version}"
        self.done: List[str] = []

    # -- small helpers

    def ok(self, line: str) -> None:
        self.done.append(line)
        self.say(f"  done  {line}")

    def wait_for(self, what: str, look: Callable[[], Optional[object]], every: float = 30,
                 limit: Optional[float] = None, required: bool = True):
        """Call `look` until it returns something. It may raise Halt to end the run."""
        end = self.clock() + (self.wait_seconds if limit is None else limit)
        told = False
        while True:
            result = look()
            if result is not None:
                return result
            if self.clock() >= end:
                if not required:
                    return None
                raise Halt(f"Still waiting for {what}. Nothing is wrong yet. "
                           "Run the same command again to carry on.", EXIT_STILL_WAITING)
            if not told:
                self.say(f"  ...   waiting for {what}")
                told = True
            self.sleep(every)

    def ask(self, lines: List[str], question: str) -> None:
        """Return only when the person types yes, now. Anything else ends the run."""
        self.say("")
        self.say("STOP: " + question)
        for line in lines:
            self.say("  - " + line)
        if self.dry_run:
            raise Halt("Dry run: this is where the script would wait for a typed yes. Nothing was changed.", 0)
        reply = self.answer("Type yes to go ahead, anything else to stop: ")
        if reply is None:
            raise Halt("Nobody can type an answer here, so nothing went ahead. Run the same command in a "
                       "terminal window to answer. An assistant must ask the owner instead.", EXIT_NEEDS_YES)
        if reply.strip().lower() != "yes":
            raise Halt("Stopped at your answer. Run the same command again when you are ready.", EXIT_NEEDS_YES)

    def merge(self, number: int, sha: str, method: str, lines: List[str], question: str,
              title: Optional[str] = None) -> str:
        """The only place that merges. The question is asked in here, so no path can skip it."""
        self.ask(lines, question)
        body = {"merge_method": method, "sha": sha}   # GitHub refuses if the branch moved after the question
        if title:
            body.update(commit_title=title, commit_message="")
        try:
            return self.github.put(f"pulls/{number}/merge", body)["sha"]
        except (Halt, NotFound) as exc:
            pull = self.github.get(f"pulls/{number}")   # the answer can be lost after the merge went through
            if pull["merged"]:
                return pull["merge_commit_sha"]
            raise Halt(f"Change {number} was NOT merged. {exc}")

    # -- reading GitHub

    def checks(self, sha: str) -> Optional[int]:
        """How many checks passed, None while they run. Halts on a failure."""
        newest: Dict[str, dict] = {}
        for run in self.github.get(f"commits/{sha}/check-runs?per_page=100")["check_runs"]:
            if run["name"] not in newest or run["id"] > newest[run["name"]]["id"]:
                newest[run["name"]] = run
        finished = [r for r in newest.values() if r["status"] == "completed"]
        gates = {g: [r for n, r in newest.items() if n == g or n.startswith(g + " / ")] for g in GATES}
        bad = [r for r in finished if r["conclusion"] not in ("success", "neutral", "skipped")]
        bad += [r for rs in gates.values() for r in rs if r["status"] == "completed" and r["conclusion"] == "skipped"]
        if bad:
            raise Halt("Failed check: " + "; ".join(f"{r['name']} ({r.get('html_url', '')})" for r in bad)
                       + ". Nothing more was merged.")
        if len(finished) < len(newest) or not all(gates.values()):
            return None
        return sum(r["conclusion"] == "success" for r in finished)

    def wait_for_checks(self, number: int, sha: str) -> int:
        def started():
            return self.github.get(f"commits/{sha}/check-runs?per_page=1")["check_runs"] or None
        if not self.wait_for(f"checks to start on change {number}", started, every=10, limit=300, required=False):
            raise Halt(f"No checks started on change {number}. Changes opened by the weekly jobs get none: close "
                       "and reopen the change on GitHub, then run the same command again.")
        passed = self.wait_for(f"the checks on change {number}", lambda: self.checks(sha))
        self.ok(f"Change {number}: all {passed} checks passed")
        return passed

    def approval_line(self, number: int) -> str:
        latest: Dict[str, str] = {}
        for review in self.github.get(f"pulls/{number}/reviews?per_page=100"):
            if review["state"] in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
                latest[review["user"]["login"]] = review["state"]
        asked = [who for who, state in latest.items() if state == "CHANGES_REQUESTED"]
        if asked:
            return f"Review: {', '.join(asked)} asked for changes."
        count = sum(state == "APPROVED" for state in latest.values())
        if count:
            return f"Review: approved by {count}."
        return "Review: nobody has approved it. GitHub asks for one approval, so merging uses your owner rights."

    def ready_pull(self, number: int) -> dict:
        def look():
            pull = self.github.get(f"pulls/{number}")
            return pull if pull["merged"] or pull["mergeable"] is not None else None
        pull = self.wait_for(f"GitHub to say whether change {number} can merge", look, every=5, limit=120)
        if not pull["merged"] and not pull["mergeable"]:
            raise Halt(f"Change {number} conflicts with {pull['base']['ref']}. Bring {pull['base']['ref']} "
                       "into its branch first.")
        return pull

    # -- step by step

    def run(self) -> None:
        origin = self.git.run("remote", "get-url", "origin").removesuffix(".git").rstrip("/")
        if not origin.replace(":", "/").lower().endswith("/" + REPO.lower()):
            raise Halt(f"This folder's origin is not {REPO}.")
        self.git.fetch("master", "develop")
        self.say(f"Release {self.version} with change {self.change}" + (" (dry run)" if self.dry_run else ""))

        release = self.find_release()
        if release and not self.change_pull()["merged"]:
            raise Halt(f"Release change {release['number']} for {self.version} exists already, without change "
                       f"{self.change}. Use a new number, or close it and delete its branch first.")
        if release is None or not release["merged"]:
            self.land_change()
            release = release or self.open_release()
            merged_as = self.land_release(release["number"])
        else:
            merged_as = release["merge_commit_sha"]
            self.ok(f"Release change {release['number']} was already merged into master")
            self.git.fetch("master")
        self.confirm_live(merged_as)

    def find_release(self) -> Optional[dict]:
        owner = REPO.split("/")[0]
        pulls = self.github.get(f"pulls?state=all&base=master&head={owner}:{self.branch}&per_page=100")
        wanted = [p for p in pulls if p["merged_at"]] or [p for p in pulls if p["state"] == "open"]
        return self.github.get(f"pulls/{wanted[0]['number']}") if wanted else None

    def change_pull(self) -> dict:
        try:
            pull = self.github.get(f"pulls/{self.change}")
        except NotFound:
            raise Halt(f"There is no change {self.change}.")
        if pull["base"]["ref"] != "develop":
            raise Halt(f"Change {self.change} goes into {pull['base']['ref']}, not develop.")
        return pull

    def land_change(self) -> None:
        pull = self.change_pull()
        if pull["merged"]:
            self.ok(f"Change {self.change} was already merged into develop")
            return
        if pull["state"] != "open" or pull["draft"]:
            raise Halt(f"Change {self.change} is {'a draft' if pull['draft'] else 'closed'}.")

        sha = self.version_pages(pull)
        passed = self.wait_for_checks(self.change, sha)
        self.ready_pull(self.change)
        self.git.fetch("develop")
        behind = self.git.run("rev-list", "--count", f"{sha}..origin/develop") != "0"
        self.merge(self.change, sha, "merge", [
            f"Change: {pull['title']}",
            f"Checks: all {passed} passed.",
            *(["Behind: develop has newer changes that these checks did not include. The checks on the release "
               "change will include them."] if behind else []),
            self.approval_line(self.change),
            "Nothing goes live yet. A yes also opens the release change, and you are asked again before that merges.",
        ], f"merge change {self.change} into develop?")
        self.git.fetch("develop")
        self.ok(f"Change {self.change} merged into develop")

    def version_pages(self, pull: dict) -> str:
        """Make sure the change carries VERSION on every version page. Returns the commit to check and merge."""
        head = pull["head"]["ref"]
        if (pull["head"]["repo"] or {}).get("full_name", "").lower() != REPO.lower():
            raise Halt(f"Change {self.change} comes from another copy of the repository. Release it by hand.")
        self.git.fetch(head)
        sha = self.git.sha(f"origin/{head}")
        pages = {path: self.git.file(sha, path) for path in [*VERSION_PATTERNS, SERVER_JSON]}
        have = {path: find_version(path, pages[path]) for path in VERSION_PATTERNS}
        develop = find_version(INIT, self.git.file("origin/develop", INIT))
        master = find_version(INIT, self.git.file("origin/master", INIT))
        if version_key(self.version) <= max(version_key(develop), version_key(master)):
            raise Halt(f"{self.version} is taken. develop has {develop} and master has {master}.")
        other = sorted(set(have.values()) - {self.version, develop})
        if other:
            raise Halt(f"Change {self.change} carries number {', '.join(other)}, and develop has {develop}. "
                       "Bring develop into its branch, or use the number it already has.")
        npm = {ref: json.loads(self.git.file(ref, NPM_PACKAGE))["version"] for ref in (sha, "origin/master")}
        files = fill_pages(pages, self.version, self.note, self.details, self.kind, self.today,
                           npm[sha] != npm["origin/master"])
        if not files:
            self.ok(f"Version pages carry {self.version}")
            return sha
        if WHATS_NEW in files and not self.note:
            raise Halt('Add a one-line note in quotes for the What\'s New page, after the version.')
        lines = [f"Pages: {', '.join(files)}"]
        if WHATS_NEW in files:
            lines += [f"What's New, public: {self.note}"] + [f"What's New, public: {d}" for d in self.details]
        self.ask(lines, f"put number {self.version} on change {self.change}?")
        commit = self.git.commit_files(sha, files, f"chore(release): v{self.version} number and What's New entry")
        self.git.push(commit, head)
        self.ok(f"Version pages filled in with {self.version}")
        return commit

    def open_release(self) -> dict:
        """Open the change into master. Its content is develop's, exactly, on top of master's history."""
        have = find_version(INIT, self.git.file("origin/develop", INIT))
        if have != self.version:
            raise Halt(f"develop carries {have}, not {self.version}.")
        if self.git.tree("origin/develop") == self.git.tree("origin/master"):
            raise Halt("develop and master hold the same files. There is nothing to release.")
        if self.dry_run:
            self.ask(self.release_lines("origin/develop"), f"put {self.version} live? (the release change is "
                     "not open yet)")
        title = f"chore(release): promote v{self.version} to master"
        existing = self.git.remote_branch(self.branch)
        if existing:
            self.git.fetch(self.branch)
            if self.git.tree(existing) != self.git.tree("origin/develop"):
                raise Halt(f"The branch {self.branch} is left over with other content. Delete it on GitHub first.")
        else:
            commit = self.git.commit_tree(self.git.tree("origin/develop"), self.git.sha("origin/master"), title)
            self.git.push(commit, self.branch)
        body = (f"Before: the live server runs v{self.live_number()}.\n\n"
                f"After: the live server runs v{self.version}. See the What's New entry for what changes.\n\n"
                "How: opened by `scripts/release.py`. The content is `develop`'s, on top of `master`'s history.")
        pull = self.github.post("pulls", {"title": title, "head": self.branch, "base": "master", "body": body})
        self.ok(f"Release change {pull['number']} opened: {pull['html_url']}")
        return pull

    def land_release(self, number: int) -> str:
        self.git.fetch("master", "develop", self.branch)
        ref = f"origin/{self.branch}"
        sha = self.git.sha(ref)
        passed = self.wait_for_checks(number, sha)
        self.ready_pull(number)
        self.git.fetch("master", "develop")
        if self.git.sha(f"{ref}^") != self.git.sha("origin/master"):
            raise Halt(f"master has moved since release change {number} was opened. Close it, delete its branch, "
                       "and run the same command again.")
        lines = [f"Checks: all {passed} passed.", self.approval_line(number), *self.release_lines(ref)]
        if self.git.tree(ref) != self.git.tree("origin/develop"):
            lines.append("Left out: develop has newer changes that are not in this release.")
        title = f"chore(release): promote v{self.version} to master (#{number})"
        merged_as = self.merge(number, sha, "squash", lines, f"merge release change {number} and put "
                               f"{self.version} live?", title)
        self.git.fetch("master")
        self.ok(f"Release change {number} merged into master")
        return merged_as

    def live_number(self) -> str:
        return find_version(INIT, self.git.file("origin/master", INIT))

    def release_lines(self, ref: str) -> List[str]:
        """What this release changes, in the words shown at the question."""
        lines = [f"Server: {self.live_number()} on master now, {self.version} after."]
        lines += [f"Includes: {title}" for title in self.included(ref)]
        old, new = (json.loads(self.git.file(r, NPM_PACKAGE))["version"] for r in ("origin/master", ref))
        if old != new:
            lines.append(f"npm: PUBLISHES llm-pricing-mcp {new} (now {old}). A published number cannot be reused.")
        elif self.git.run("diff", "--name-only", "origin/master", ref, "--", NPM_DIR):
            lines.append(f"npm: files changed, but the number is still {old}, so nothing new is published.")
        registry = self.registry_change("origin/master", ref)
        if registry:
            lines.append(f"MCP Registry: PUBLISHES listing {registry}.")
        return lines

    def registry_change(self, old_ref: str, new_ref: str) -> Optional[str]:
        old, new = (json.loads(self.git.file(r, SERVER_JSON))["version"] for r in (old_ref, new_ref))
        return new if new != old else None

    def included(self, ref: str) -> List[str]:
        """Titles of the changes on develop that master does not have yet, newest first."""
        master_tree, wanted = self.git.tree("origin/master"), self.git.tree(ref)
        log = self.git.run("log", "--first-parent", "-n", "300", "--format=%T%x1f%s%x1f%b%x1e", "origin/develop")
        rows = [r.strip("\n").split("\x1f") for r in log.split("\x1e") if r.strip()]
        trees = [r[0] for r in rows]
        if master_tree not in trees or wanted not in trees:
            return ["changes that could not be listed one by one. Look at the release change on GitHub."]
        titles = []
        for i in range(trees.index(wanted), trees.index(master_tree)):
            if trees[i] == trees[i + 1]:
                continue   # a merge that changed no file
            found = re.match(r"Merge pull request #(\d+)", rows[i][1])
            first_line = next((ln for ln in rows[i][2].splitlines() if ln.strip()), "")
            titles.append(f"change {found.group(1)}, {first_line}" if found and first_line else rows[i][1])
        return titles

    # -- after the merge

    def confirm_live(self, sha: str) -> None:
        self.git.run("cat-file", "-e", f"{sha}^{{commit}}")
        run = self.wait_for("the deploy", lambda: self.finished_run("ci-cd.yml", sha))
        jobs = self.github.get(f"actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
        deploy = next((j for j in jobs if j["name"] == "deploy_fly"), None)
        if not deploy or deploy["conclusion"] != "success":
            failed = [j["name"] for j in jobs if j["conclusion"] not in ("success", "skipped", "neutral")]
            live = (self.fetch_json(HEALTH_URL) or {}).get("version")
            raise Halt(f"MERGED, BUT NOT LIVE. {self.version} is on master, but this failed: "
                       f"{', '.join(failed) or 'the deploy did not run'}. "
                       + (f"The live server still says {live}. " if live else "The live server could not be read. ")
                       + f"Details: {run['html_url']} . Nothing was run again. After a new run there passes, "
                       "run the same command to check the rest.")
        self.ok("Deploy finished")

        problems, unread = [], []

        def health():
            found = (self.fetch_json(HEALTH_URL) or {}).get("version")
            return found if found == self.version else None
        # GitHub publishes the release entry only after its own look at the live server showed this number.
        entry = self.wait_for("the GitHub release", self.release_entry, every=10, limit=120, required=False)
        if self.wait_for("the live server", health, every=10, limit=180 if not entry else 30, required=False):
            self.ok(f"Live server says {self.version}")
        else:
            found = (self.fetch_json(HEALTH_URL) or {}).get("version")
            if found:
                problems.append(f"the live server says {found}, not {self.version}")
            elif entry:
                unread.append("the live server could not be read from here, but the deploy saw the new number on it")
            else:
                problems.append("the live server could not be read")
        if entry:
            self.ok(f"GitHub release v{self.version} published")
        else:
            problems.append(f"there is no GitHub release v{self.version}")

        npm_old, npm_new = (json.loads(self.git.file(r, NPM_PACKAGE))["version"] for r in (f"{sha}^", sha))
        if npm_new != npm_old:
            self.confirm_published(f"npm llm-pricing-mcp {npm_new}", "npm-publish.yml", sha,
                                   f"https://registry.npmjs.org/llm-pricing-mcp/{npm_new}", problems, unread)
        listing = self.registry_change(f"{sha}^", sha)
        if listing:
            name = json.loads(self.git.file(sha, SERVER_JSON))["name"].replace("/", "%2F")
            self.confirm_published(f"MCP Registry listing {listing}", "mcp-registry-publish.yml", sha,
                                   f"{REGISTRY_URL}/{name}/versions/{listing}", problems, unread)
        self.summary(problems, unread)

    def finished_run(self, workflow: str, sha: str) -> Optional[dict]:
        runs = self.github.get(f"actions/workflows/{workflow}/runs?head_sha={sha}&per_page=20")["workflow_runs"]
        runs = [r for r in runs if r["event"] != "pull_request"]
        newest = max(runs, key=lambda r: r["id"], default=None)
        return newest if newest and newest["status"] == "completed" else None

    def release_entry(self) -> Optional[dict]:
        try:
            return self.github.get(f"releases/tags/v{self.version}")
        except NotFound:
            return None

    def confirm_published(self, what: str, workflow: str, sha: str, url: str, problems: List[str],
                          unread: List[str]) -> None:
        run = self.wait_for(what, lambda: self.finished_run(workflow, sha), limit=1200, required=False)
        page = self.fetch_json(url)
        if page:
            self.ok(f"{what} is public")
        elif run and run["conclusion"] == "success" and page is None:
            unread.append(f"{what} could not be read from here, but its publish job passed")
        else:
            problems.append(f"{what} is not public" + (f" ({run['html_url']})" if run else ""))

    def summary(self, problems: List[str], unread: List[str]) -> None:
        self.say("")
        self.say(f"Release {self.version}")
        for line in self.done:
            self.say(f"  - {line}")
        for line in unread:
            self.say(f"  - Not checked directly: {line}")
        if problems:
            raise Halt("NOT FINISHED: " + "; ".join(problems) + ".")
        self.say(f"PASS: {self.version} is live.")


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("change", type=int, help="number of the open change into develop")
    ap.add_argument("version", help="new release number, such as 1.2.3")
    ap.add_argument("note", nargs="?", default="", help="one line for the What's New page, in quotes")
    ap.add_argument("--detail", action="append", default=[], help="a further What's New line; may be repeated")
    ap.add_argument("--kind", choices=sorted(KINDS), help="default: fix for x.y.Z, feature otherwise")
    ap.add_argument("--dry-run", action="store_true", help="read and report up to the first question, change nothing")
    ap.add_argument("--wait", type=float, default=45, metavar="MINUTES", help="longest wait for GitHub (default 45)")
    args = ap.parse_args(argv)
    version = args.version.lstrip("v")
    if not re.fullmatch(r"\d+\.\d+\.\d+", version):
        ap.error(f"not a release number: {args.version}")
    for stream in (sys.stdout, sys.stderr):   # a title with an unusual letter must not crash a Windows window
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace", line_buffering=True)
    try:
        Release(args.change, version, args.note, args.detail, args.kind or "", args.dry_run, args.wait).run()
        return 0
    except Halt as halt:
        print(f"\n{halt}")
        return halt.code
    except NotFound as missing:
        print(f"\nGitHub has nothing at {missing}, or your sign-in cannot see it. Try: gh auth status")
        return EXIT_PROBLEM
    except FileNotFoundError as missing:
        print(f"\nCannot find {missing.filename}. This script needs git and GitHub's command-line tool, gh.")
        return EXIT_PROBLEM
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to carry on from here.")
        return EXIT_NEEDS_YES


if __name__ == "__main__":
    sys.exit(main())
