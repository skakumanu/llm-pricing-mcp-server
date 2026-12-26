"""Tests for scripts/release.py: a whole release against a throwaway git origin and a stand-in GitHub.

What matters most here: nothing merges without a yes typed at that question, a release that merged but did
not deploy is reported as not live, and running the same command again carries on where it stopped.
"""
import datetime as dt
import importlib.util
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

project_root = Path(__file__).parent.parent
SCRIPT = project_root / "scripts" / "release.py"
spec = importlib.util.spec_from_file_location("release_script", SCRIPT)
rel = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rel)

TODAY = dt.date(2026, 12, 26)
GATE_JOBS = ["test", "lint", "osv_scan / osv-scan", "security", "secret_scan"]


def git(*args, cwd, data=None):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True,
                          input=data).stdout.strip()


def pages(version, npm="1.0.0", listing="1.0.0"):
    return {
        "src/__init__.py": f'"""x."""\n__version__ = "{version}"\n',
        "package.json": f'{{\n  "name": "x",\n  "version": "{version}",\n  "a": 1\n}}\n',
        "docs/ARCHITECTURE.md": f"# A\n\n**Version**: v{version} | **Last updated**: 2026-12-01\n",
        "static/whats-new/index.html": f'<div>\n  <!-- v0.0.9 -->\n  <!-- v{version} -->\n'
                                       '  <div class="release latest">\n    old\n  </div>\n</div>\n',
        "server.json": f'{{\n  "name": "io.github.x/y",\n  "version": "{listing}",\n'
                       f'  "packages": [\n    {{"version": "{npm}"}}\n  ]\n}}\n',
        "npm/llm-pricing-mcp/package.json": json.dumps({"version": npm}),
    }


class FakeGitHub:
    """Pull requests, checks and runs in memory; merges are real commits on the throwaway origin."""

    def __init__(self, origin, work):
        self.origin, self.work = origin, work
        self.pulls, self.writes, self.reviews = {}, [], []
        self.conclusions = {}                       # job name -> conclusion on every commit
        self.jobs = {}                              # job name -> conclusion on the master run
        self.releases, self.no_checks = set(), False
        self.live = {"version": "1.0.0"}
        self.publish = "success"

    def add(self, number, head, base, title):
        self.pulls[number] = {
            "number": number, "title": title, "state": "open", "draft": False, "merged": False, "merged_at": None,
            "merge_commit_sha": None, "mergeable": True, "html_url": f"https://github.test/{number}",
            "head": {"ref": head, "repo": {"full_name": rel.REPO}}, "base": {"ref": base}}
        return self.pulls[number]

    def get(self, path):
        path, _, query = path.partition("?")
        if path == "pulls":
            head = re.search(r"head=[^:]+:([^&]+)", query).group(1)
            return [p for p in self.pulls.values() if p["head"]["ref"] == head]
        if path.endswith("/reviews"):
            return self.reviews
        if path.startswith("pulls/"):
            number = int(path.split("/")[1])
            if number not in self.pulls:
                raise rel.NotFound(path)
            return dict(self.pulls[number])
        if path.endswith("/check-runs"):
            names = [] if self.no_checks else GATE_JOBS + ["deploy_fly", "Analyze"]
            return {"check_runs": [{
                "id": i, "name": n, "status": "completed",
                "conclusion": self.conclusions.get(n, "skipped" if n == "deploy_fly" else "success")}
                for i, n in enumerate(names)]}
        if path.startswith("actions/workflows/"):
            conclusion = self.publish if "publish" in path else "success"
            return {"workflow_runs": [{"id": 7, "event": "push", "status": "completed", "conclusion": conclusion,
                                       "html_url": "https://github.test/run/7"}]}
        if path.startswith("actions/runs/"):
            return {"jobs": [{"name": n, "conclusion": self.jobs.get(n, "success")}
                             for n in GATE_JOBS + ["deploy_fly"]]}
        if path.startswith("releases/tags/"):
            if path.rsplit("/", 1)[1] not in self.releases:
                raise rel.NotFound(path)
            return {"id": 1}
        raise AssertionError(path)

    def post(self, path, body):
        assert path == "pulls"
        self.writes.append(("open", body["base"]))
        return self.add(900, body["head"], body["base"], body["title"])

    def put(self, path, body):
        number = int(path.split("/")[1])
        pull = self.pulls[number]
        base, head = pull["base"]["ref"], pull["head"]["ref"]
        assert git("rev-parse", head, cwd=self.origin) == body["sha"], "merging something else than was shown"
        self.writes.append(("merge", base))
        tree = git("merge-tree", "--write-tree", base, head, cwd=self.origin).splitlines()[0]
        parents = ["-p", base] + (["-p", head] if body["merge_method"] == "merge" else [])
        message = body.get("commit_title") or f"Merge pull request #{number} from x/{head}\n\n{pull['title']}"
        sha = git("commit-tree", tree, *parents, "-F", "-", cwd=self.origin, data=message)
        git("update-ref", f"refs/heads/{base}", sha, cwd=self.origin)
        pull.update(merged=True, merged_at="now", state="closed", merge_commit_sha=sha)
        if base == "master" and "failure" not in self.jobs.values():
            version = re.search(r'"(\d+\.\d+\.\d+)"', git("show", f"{sha}:src/__init__.py", cwd=self.origin)).group(1)
            self.live = {"version": version}
            self.releases.add(f"v{version}")
        return {"sha": sha}


class World:
    def __init__(self, tmp_path):
        self.origin = tmp_path / "skakumanu" / "llm-pricing-mcp-server.git"
        self.work = tmp_path / "work"
        self.origin.parent.mkdir()
        git("init", "-q", "--bare", "-b", "master", str(self.origin), cwd=tmp_path)
        git("clone", "-q", str(self.origin), str(self.work), cwd=tmp_path)
        for where in (self.origin, self.work):
            git("config", "user.email", "test@example.com", cwd=where)
            git("config", "user.name", "Test", cwd=where)
        self.commit("master", {**pages("1.0.0"), "gone.txt": "old\n"}, "start", new=True)
        git("push", "-q", "origin", "master", "master:develop", cwd=self.work)
        self.github = FakeGitHub(self.origin, self.work)
        self.said, self.asked = [], []
        self.web = {}

    def commit(self, branch, files, message, new=False, delete=()):
        if new:
            git("checkout", "-q", "-B", branch, cwd=self.work)
        for path, text in files.items():
            target = self.work / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="")
        for path in delete:
            (self.work / path).unlink()
        git("add", "-A", cwd=self.work)
        git("commit", "-q", "-m", message, cwd=self.work)

    def change(self, number=12, version="1.0.0", files=None, delete=(), **kw):
        branch = f"feature/c{number}"
        git("fetch", "-q", "origin", cwd=self.work)
        git("checkout", "-q", "-B", branch, "origin/develop", cwd=self.work)
        self.commit(branch, {**pages(version, **kw), f"new{number}.txt": "new\n", **(files or {})}, f"c{number}",
                    delete=delete)
        git("push", "-q", "origin", branch, cwd=self.work)
        return self.github.add(number, branch, "develop", f"feat: change {number}")

    def release(self, version="1.1.0", answers=(), note="", change=12, **kw):
        replies = list(answers)
        now = [0.0]

        def answer(question):
            self.asked.append("\n".join(self.said))
            return replies.pop(0) if replies else None

        def fetch_json(url):
            return self.github.live if url == rel.HEALTH_URL else self.web.get(url, {})

        def sleep(seconds):
            now[0] += seconds
        rel.Release(change, version, note, git=rel.Git(self.work), github=self.github, answer=answer,
                    fetch_json=fetch_json, sleep=sleep, clock=lambda: now[0], today=TODAY,
                    say=self.said.append, **kw).run()

    def text(self):
        return "\n".join(self.said)

    def show(self, ref, path):
        return git("show", f"{ref}:{path}", cwd=self.origin)

    def tree(self, ref):
        return git("rev-parse", f"{ref}^{{tree}}", cwd=self.origin)

    def merges(self):
        return [base for what, base in self.github.writes if what == "merge"]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


class TestWholeRelease:
    def test_two_yeses_take_a_change_live(self, world):
        world.change(version="1.1.0", delete=["gone.txt"])
        world.release(answers=["yes", "yes"])
        assert world.merges() == ["develop", "master"]
        assert world.tree("master") == world.tree("develop")          # deletions included
        assert "PASS: 1.1.0 is live." in world.text()
        assert len(world.asked) == 2

    def test_version_pages_are_filled_in_after_a_yes(self, world):
        world.change()
        world.release(answers=["yes"] * 3, note="Prices link to <each> page", details=["One & two"])
        for path in ("src/__init__.py", "package.json", "docs/ARCHITECTURE.md"):
            assert "1.1.0" in world.show("master", path)
        page = world.show("master", "static/whats-new/index.html")
        assert page.count('class="release latest"') == 1
        assert page.index("v1.1.0 -->") < page.index("v1.0.0 -->")
        assert "Prices link to &lt;each&gt; page" in page and "<li>One &amp; two</li>" in page
        assert "Dec 26, 2026" in page and "tag-feature" in page
        assert '"version": "1.0.0"' in world.show("master", "server.json")    # npm did not change
        assert "Prices link to <each> page" in world.asked[0]                 # public text is shown first

    def test_uncommitted_work_is_left_alone(self, world):
        world.change()
        (world.work / "package.json").write_text("half-done")
        branch = git("branch", "--show-current", cwd=world.work)
        world.release(answers=["yes"] * 3, note="Note")
        assert (world.work / "package.json").read_text() == "half-done"
        assert git("branch", "--show-current", cwd=world.work) == branch

    def test_other_unreleased_changes_are_named_at_the_question(self, world):
        world.change(number=11, version="1.0.1")
        with pytest.raises(rel.Halt):
            world.release("1.0.1", answers=["yes", "no"], change=11)
        world.github.pulls[900]["state"] = "closed"
        world.change(version="1.1.0")
        world.release(answers=["yes", "yes"])
        assert "Includes: change 12, feat: change 12" in world.asked[-1]
        assert "Includes: change 11, feat: change 11" in world.asked[-1]

    def test_checks_that_ran_before_develop_moved_are_pointed_out(self, world):
        world.change(version="1.1.0")
        sha = git("commit-tree", world.tree("develop"), "-p", "develop", "-m", "other", cwd=world.origin)
        with pytest.raises(rel.Halt):
            world.release(answers=["no"])
        assert "Behind:" not in world.asked[-1]
        git("update-ref", "refs/heads/develop", sha, cwd=world.origin)
        with pytest.raises(rel.Halt):
            world.release(answers=["no"])
        assert "Behind: develop has newer changes" in world.asked[-1]

    def test_npm_and_registry_are_announced_and_checked(self, world):
        world.change(version="1.0.0", npm="1.1.0")
        world.web = {"https://registry.npmjs.org/llm-pricing-mcp/1.1.0": {"version": "1.1.0"},
                     f"{rel.REGISTRY_URL}/io.github.x%2Fy/versions/1.1.0": {"server": 1}}
        world.release(answers=["yes"] * 3, note="Note")
        assert "PUBLISHES llm-pricing-mcp 1.1.0 (now 1.0.0)" in world.asked[2]
        assert "PUBLISHES listing 1.1.0" in world.asked[2]
        assert "npm llm-pricing-mcp 1.1.0 is public" in world.text()

    def test_npm_that_did_not_arrive_is_not_a_pass(self, world):
        world.change(version="1.1.0", npm="1.1.0", listing="1.1.0")
        world.github.publish = "failure"
        with pytest.raises(rel.Halt, match="NOT FINISHED: npm llm-pricing-mcp 1.1.0 is not public"):
            world.release(answers=["yes", "yes"])


class TestNothingMergesWithoutATypedYes:
    @pytest.mark.parametrize("reply", ["", "y", "no", "yes please", "1", None])
    def test_first_merge(self, world, reply):
        world.change(version="1.1.0")
        with pytest.raises(rel.Halt) as halt:
            world.release(answers=[reply])
        assert halt.value.code == rel.EXIT_NEEDS_YES
        assert world.github.writes == []

    @pytest.mark.parametrize("reply", ["", "no", None])
    def test_second_merge(self, world, reply):
        world.change(version="1.1.0")
        with pytest.raises(rel.Halt):
            world.release(answers=["yes", reply])
        assert world.merges() == ["develop"]
        assert world.github.live == {"version": "1.0.0"}

    def test_version_pages(self, world):
        world.change()
        before = git("rev-parse", "feature/c12", cwd=world.origin)
        with pytest.raises(rel.Halt):
            world.release(answers=["no"], note="Note")
        assert git("rev-parse", "feature/c12", cwd=world.origin) == before

    def test_the_missing_approval_is_said_at_each_merge(self, world):
        world.change(version="1.1.0")
        world.release(answers=["yes", "yes"])
        assert [t.count("nobody has approved it") for t in world.asked] == [1, 2]

    def test_piped_input_is_no_answer(self):
        code = ("import importlib.util as u; s = u.spec_from_file_location('r', r'%s'); m = u.module_from_spec(s); "
                "s.loader.exec_module(m); print(m.typed_answer('?'))" % SCRIPT)
        out = subprocess.run([sys.executable, "-c", code], input="yes\n", capture_output=True, text=True)
        assert out.stdout.strip() == "None", out.stderr

    def test_no_option_gives_the_yes_beforehand(self):
        out = subprocess.run([sys.executable, str(SCRIPT), "12", "1.1.0", "--yes"], capture_output=True, text=True)
        assert out.returncode == 2 and "unrecognized arguments" in out.stderr

    def test_one_place_merges_and_it_asks(self):
        source = SCRIPT.read_text(encoding="utf-8")
        assert source.count("/merge") == 1 and source.count("github.put(") == 1
        body = source[source.index("    def merge("):source.index("    # -- reading GitHub")]
        assert body.index("self.ask(") < body.index("github.put(")

    def test_dry_run_changes_nothing(self, world):
        world.change(version="1.1.0")
        refs = git("for-each-ref", cwd=world.origin)
        with pytest.raises(rel.Halt) as halt:
            world.release(answers=["yes", "yes"], dry_run=True)
        assert halt.value.code == 0
        assert world.github.writes == [] and world.asked == []
        assert git("for-each-ref", cwd=world.origin) == refs


class TestThingsThatGoWrong:
    def test_merged_but_not_live(self, world):
        """Dec 24, 2026: 1.99.7 merged, one test failed on master, and the deploy was skipped."""
        world.change(version="1.1.0")
        world.github.jobs = {"test": "failure", "deploy_fly": "skipped"}
        with pytest.raises(rel.Halt) as halt:
            world.release(answers=["yes", "yes"])
        message = str(halt.value)
        assert message.startswith("MERGED, BUT NOT LIVE. 1.1.0 is on master, but this failed: test.")
        assert "still says 1.0.0" in message and "https://github.test/run/7" in message
        assert "PASS" not in world.text()

    def test_server_on_the_old_number_is_not_a_pass(self, world):
        world.change(version="1.1.0")
        world.release(answers=["yes", "yes"])
        world.github.live = {"version": "1.0.0"}
        with pytest.raises(rel.Halt, match="NOT FINISHED: the live server says 1.0.0, not 1.1.0"):
            world.release()

    def test_unreadable_server_is_said(self, world):
        world.change(version="1.1.0")
        world.release(answers=["yes", "yes"])
        world.github.live = None
        world.release()
        assert "Not checked directly: the live server could not be read from here" in world.text()

    @pytest.mark.parametrize("job,conclusion", [("test", "failure"), ("Analyze", "failure"), ("lint", "cancelled"),
                                                ("osv_scan / osv-scan", "skipped")])
    def test_failed_check_stops_before_the_question(self, world, job, conclusion):
        world.change(version="1.1.0")
        world.github.conclusions = {job: conclusion}
        with pytest.raises(rel.Halt, match="Failed check: " + re.escape(job)):
            world.release(answers=["yes", "yes"])
        assert world.github.writes == [] and world.asked == []

    def test_no_checks_is_not_a_pass(self, world):
        world.change(version="1.1.0")
        world.github.no_checks = True
        with pytest.raises(rel.Halt, match="No checks started"):
            world.release(answers=["yes", "yes"])
        assert world.github.writes == []

    def test_conflict(self, world):
        world.change(version="1.1.0")["mergeable"] = False
        with pytest.raises(rel.Halt, match="conflicts with develop"):
            world.release(answers=["yes"])

    def test_taken_or_wrong_number(self, world):
        world.change(version="1.2.0")
        with pytest.raises(rel.Halt, match="1.0.0 is taken"):
            world.release("1.0.0", answers=["yes"])
        with pytest.raises(rel.Halt, match="carries number 1.2.0"):
            world.release("1.3.0", answers=["yes"], note="Note")

    def test_note_is_needed_for_a_new_entry(self, world):
        world.change()
        with pytest.raises(rel.Halt, match="one-line note"):
            world.release(answers=["yes"])

    def test_master_moved_after_the_release_change_opened(self, world):
        world.change(version="1.1.0")
        with pytest.raises(rel.Halt):
            world.release(answers=["yes", "no"])
        sha = git("commit-tree", world.tree("master"), "-p", "master", "-m", "other", cwd=world.origin)
        git("update-ref", "refs/heads/master", sha, cwd=world.origin)
        with pytest.raises(rel.Halt, match="master has moved"):
            world.release(answers=["yes"])

    def test_a_number_that_was_released_without_this_change(self, world):
        world.change(version="1.1.0")
        world.release(answers=["yes", "yes"])
        world.change(number=13, version="1.1.0")
        with pytest.raises(rel.Halt, match="without change 13"):
            world.release(change=13, answers=["yes", "yes"])

    def test_wrong_folder(self, world, tmp_path):
        git("remote", "set-url", "origin", str(tmp_path / "else.git"), cwd=world.work)
        with pytest.raises(rel.Halt, match="origin is not"):
            world.release()

    def test_sign_in_in_an_address_is_not_printed(self, world):
        with pytest.raises(rel.Halt) as halt:
            rel.Git(world.work).run("fetch", "https://user:hidden-value@localhost:1/x.git")
        assert "hidden-value" not in str(halt.value)


class TestCarriesOn:
    def test_after_each_stop(self, world):
        world.change(version="1.1.0")
        for answers in (["no"], ["yes", "no"], ["yes"], []):
            try:
                world.release(answers=answers)
            except rel.Halt:
                pass
        assert world.merges() == ["develop", "master"]
        assert world.github.writes.count(("open", "master")) == 1
        assert "PASS: 1.1.0 is live." in world.said[-1]

    def test_after_a_new_run_fixed_the_deploy(self, world):
        world.change(version="1.1.0")
        world.github.jobs = {"test": "failure", "deploy_fly": "skipped"}
        with pytest.raises(rel.Halt):
            world.release(answers=["yes", "yes"])
        world.github.jobs, world.github.live = {}, {"version": "1.1.0"}
        world.github.releases.add("v1.1.0")
        world.release()
        assert world.said[-1] == "PASS: 1.1.0 is live."
        assert len(world.merges()) == 2

    def test_newer_work_on_develop_is_said_to_be_left_out(self, world):
        world.change(version="1.1.0")
        with pytest.raises(rel.Halt):
            world.release(answers=["yes", "no"])
        world.change(number=13, version="1.2.0")
        world.github.put("pulls/13/merge", {"sha": git("rev-parse", "feature/c13", cwd=world.origin),
                                            "merge_method": "merge"})
        world.release(answers=["yes"])
        assert "Left out: develop has newer changes" in world.asked[-1]
        assert '"1.1.0"' in world.show("master", "src/__init__.py")


class TestAgainstThisRepository:
    def test_gates_match_the_workflow(self):
        workflow = (project_root / ".github/workflows/ci-cd.yml").read_text(encoding="utf-8")
        needs = re.search(r"deploy_fly:\n    needs: \[([^\]]+)\]", workflow).group(1)
        assert tuple(n.strip() for n in needs.split(",")) == rel.GATES

    def test_real_version_pages_fill_in(self):
        names = [*rel.VERSION_PATTERNS, rel.SERVER_JSON]
        real = {n: (project_root / n).read_bytes() for n in names}
        old = rel.find_version(rel.INIT, real[rel.INIT])
        new = "9.0.0"
        out = rel.fill_pages(real, new, "A note", ["A line"], "feature", TODAY, True)
        assert set(out) == set(names)
        for path in rel.VERSION_PATTERNS:
            assert rel.find_version(path, out[path]) == new
        for path in (rel.INIT, rel.PACKAGE, rel.ARCHITECTURE, rel.SERVER_JSON):
            before, after = real[path].splitlines(), out[path].splitlines()
            assert len(before) == len(after) and sum(a != b for a, b in zip(before, after)) == 1, path
        assert json.loads(out[rel.SERVER_JSON])["version"] == new
        page = out[rel.WHATS_NEW].decode("utf-8")
        assert page.count('class="release latest"') == 1 and f"<!-- v{old} -->" in page

    def test_windows_line_endings_are_kept(self):
        real = {n: (project_root / n).read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
                for n in rel.VERSION_PATTERNS}
        out = rel.fill_pages(real, "9.0.0", "A note", [], "fix", TODAY, False)
        for path, content in out.items():
            assert content.count(b"\n") == content.count(b"\r\n"), path
