"""scripts/weekly_price_update.py: one tested change a week, and what happens when a part fails.

The part scripts have tests of their own. Here they are replaced by small stand-ins that write
the same files in a throwaway git repository, so no test touches the network or this checkout.
"""
import json
import subprocess
import sys
from pathlib import Path

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))
sys.path.insert(0, str(project_root / "scripts"))

import weekly_price_update as weekly  # noqa: E402

FILES = {
    "refresh-snapshot": "data/model_prices_snapshot.json",
    "retire": "src/services/nebius_pricing.py",
    "pickup": "data/registry_models/google.json",
    "reconfirm": "src/services/openai_pricing.py",
    "refresh-exchange-rates": "data/exchange_rates.json",
    "refresh-quality-scores": "data/quality_scores.json",
}
ALL = list(FILES)


def git(root, *args):
    return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          cwd=root, check=True, capture_output=True, text=True).stdout


class StandIn(weekly.Build):
    """Each part writes "new" to its file; *breaks* says which tests fail for which files."""
    problem = {}      # part -> exception it raises
    writes = {}       # part -> other file it writes instead
    breaks = staticmethod(lambda new, targets: set())
    judged = {}

    def run_part(self, key):
        if key in self.problem:
            (self.root / FILES[key]).write_text("half done")
            (self.root / "left_behind.txt").write_text("x")
            raise self.problem[key]
        (self.root / self.writes.get(key, FILES[key])).write_text("new")
        return f"report of {key}"

    def failures(self, targets):
        self.last_summary = "10 passed"
        self.runs = getattr(self, "runs", []) + [list(targets)]
        new = {k for k, f in FILES.items() if (self.root / f).read_text() == "new"}
        return set(self.breaks(new, list(targets)))

    def judge(self):
        return self.judged, {"audit": "success", "newest-models": "success"}


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "repo"
    for f in FILES.values():
        (root / f).parent.mkdir(parents=True, exist_ok=True)
        (root / f).write_text("old")
    git(tmp_path, "init", "-q", str(root))
    git(root, "add", "-A")
    git(root, "commit", "-qm", "develop")
    return root


def build(repo, **attrs):
    return type("B", (StandIn,), attrs)(repo.parent / "work", "2026-12-28", root=repo)


def changed(result):
    return sorted(k for k, f in FILES.items() if f in result["files"])


class TestOneChange:
    def test_every_part_ends_in_one_result_in_a_fixed_order(self, repo):
        b = build(repo)
        result = b.run()
        assert changed(result) == sorted(ALL) and set(result["parts"].values()) == {"updated"}
        subjects = git(repo, "log", "--reverse", "--format=%s", f"{result['base']}..{result['head']}").splitlines()
        assert [s.split(", ")[1] for s in subjects] == [p.title.lower() for p in weekly.PARTS]
        assert b.runs[-1] == ["tests/"], "the full suite runs last, on the combined update"
        body = (b.work / "body.md").read_text()
        assert "The full test suite passed on the combined update" in body
        assert body.index("need your judgment") < body.index("What this change holds") < body.index("<details>")

    def test_new_models_are_picked_up_after_the_registry_copy_and_the_retirements(self):
        """Dec 22 2026: retirements were made against a newer copy than the pickup, and a coverage test failed."""
        order = [p.key for p in weekly.PARTS]
        assert order.index("refresh-snapshot") < order.index("retire") < order.index("pickup")

    def test_refuses_to_start_on_unsaved_work(self, repo):
        (repo / "mine.txt").write_text("keep me")
        with pytest.raises(SystemExit):
            build(repo).run()
        assert (repo / "mine.txt").read_text() == "keep me"


class TestAPartFails:
    def test_the_other_parts_go_ahead_and_nothing_half_done_stays(self, repo):
        result = build(repo, problem={"pickup": weekly.PartFailed("it broke")}).run()
        assert changed(result) == sorted(set(ALL) - {"pickup"})
        assert result["parts"]["pickup"] == "failed" and result["reasons"]["pickup"] == "it broke"
        assert result["jobs"]["pickup"] == "failure" and result["jobs"]["retire"] == "success"
        assert (repo / FILES["pickup"]).read_text() == "old" and not (repo / "left_behind.txt").exists()

    def test_a_refused_registry_copy_holds_back_only_what_reads_it(self, repo):
        result = build(repo, problem={"refresh-snapshot": weekly.PartFailed("refused")}).run()
        assert changed(result) == ["refresh-exchange-rates", "refresh-quality-scores"]
        assert {result["parts"][k] for k in ("retire", "pickup", "reconfirm")} == {"waiting"}
        assert result["jobs"]["pickup"] == "skipped", "waiting is not a second failure"

    def test_a_source_that_does_not_answer_is_not_a_failure(self, repo):
        result = build(repo, problem={"refresh-exchange-rates": weekly.SourceUnavailable("no answer")}).run()
        assert result["parts"]["refresh-exchange-rates"] == "unavailable"
        assert result["jobs"]["refresh-exchange-rates"] == "skipped" and "failure" not in result["jobs"].values()

    def test_a_part_that_writes_elsewhere_is_undone(self, repo):
        result = build(repo, writes={"reconfirm": "src/services/price_oracle.py"}).run()
        assert result["parts"]["reconfirm"] == "failed" and "price_oracle.py" in result["reasons"]["reconfirm"]
        assert not (repo / "src/services/price_oracle.py").exists()

    def test_a_part_that_fails_its_own_tests_is_undone(self, repo):
        breaks = staticmethod(lambda new, targets: {"tests/test_currency.py::test_x"}
                              if targets == ["tests/test_currency.py"] and "refresh-exchange-rates" in new else set())
        result = build(repo, breaks=breaks).run()
        assert result["parts"]["refresh-exchange-rates"] == "failed"
        assert changed(result) == sorted(set(ALL) - {"refresh-exchange-rates"})

    def test_nothing_new_makes_no_change(self, repo):
        for f in FILES.values():
            (repo / f).write_text("new")
        git(repo, "commit", "-qam", "already merged")
        result = build(repo).run()
        assert result["files"] == [] and set(result["parts"].values()) == {"unchanged"}


COVERAGE = "tests/test_new_providers.py::test_coverage"
SUITE = (["tests/"], ["tests/test_new_providers.py"])


class TestTheFullSuiteFails:
    def test_only_the_smallest_set_that_breaks_it_is_left_out(self, repo):
        breaks = staticmethod(lambda new, targets: {COVERAGE} if "retire" in new and targets in SUITE else set())
        b = build(repo, breaks=breaks)
        result = b.run()
        assert changed(result) == sorted(set(ALL) - {"retire"})
        assert result["parts"]["retire"] == "failed" and COVERAGE in result["reasons"]["retire"]
        assert result["jobs"]["retire"] == "failure" and b.runs[-1] == ["tests/"]
        assert "report of retire" not in (b.work / "body.md").read_text()

    def test_leaving_out_the_registry_copy_takes_its_readers_with_it(self, repo):
        breaks = staticmethod(lambda new, targets: {COVERAGE} if "refresh-snapshot" in new and targets in SUITE else set())
        assert changed(build(repo, breaks=breaks).run()) == ["refresh-exchange-rates", "refresh-quality-scores"]

    def test_a_failure_develop_already_has_is_named_and_blocks_nothing(self, repo):
        result = build(repo, breaks=staticmethod(lambda new, t: {COVERAGE} if t in SUITE else set())).run()
        assert changed(result) == sorted(ALL)
        assert "Already failing on develop" in result["tests"] and COVERAGE in result["tests"]

    def test_a_one_off_failure_is_run_again(self, repo):
        result = build(repo, breaks=staticmethod(lambda new, t: {COVERAGE} if t == ["tests/"] else set())).run()
        assert changed(result) == sorted(ALL) and "passed when run again" in result["tests"]

    def test_when_nothing_helps_no_change_is_offered(self, repo):
        breaks = staticmethod(lambda new, targets: {COVERAGE} if new and targets in SUITE else set())
        result = build(repo, breaks=breaks).run()
        assert result["files"] == [] and set(result["parts"].values()) == {"failed"}
        assert "nothing is offered this week" in result["tests"]

    def test_choices_start_small_and_never_strand_a_part(self):
        choices = weekly.left_out_choices(ALL)
        assert [len(c) for c in choices] == sorted(len(c) for c in choices)
        assert ("refresh-snapshot",) not in choices and ("retire",) in choices
        assert ("refresh-snapshot", "retire", "pickup", "reconfirm") in choices


class TestJudgmentList:
    def test_only_large_registry_moves_are_listed(self):
        def change(model, old, new):
            return {"provider": "Novita", "model": model, "old_input_per_1k": old, "new_input_per_1k": new,
                    "old_output_per_1k": 1.0, "new_output_per_1k": 1.0}
        report = {"providers": [{"changes": [change("small", 1.0, 1.4), change("half", 1.0, 0.5),
                                             change("free", 1.0, 0.0)]}]}
        assert [m["model"] for m in weekly.large_moves(report)] == ["free", "half"]

    def test_a_long_list_is_cut_and_foreign_text_stays_text(self):
        data = {"by_hand": [{"provider": "@someone", "model": f"m{i}|[x](http://evil.example)",
                             "deprecation_date": "2026-01-01"} for i in range(20)]}
        text = weekly.render_judgment(data)
        assert "(20 new)" in text and "and 5 more" in text and "@someone" not in text
        assert "| `m0\\|\\[x\\](http://evil.example)` |" in text

    def test_a_check_that_stopped_is_never_shown_as_nothing_to_do(self):
        text = weekly.render_judgment({"errors": {"audit": "registry unreadable"}})
        assert "not complete" in text and "Nothing new" not in text

    def test_the_body_stays_under_githubs_limit(self):
        result = {"parts": dict.fromkeys(ALL, "updated"), "reasons": {}, "tests": "ok"}
        reports = {k: "a line\n" * 20_000 for k in ALL}
        body = weekly.render_body(result, {}, reports, weekly.MAX_BODY)
        assert len(body) <= weekly.MAX_BODY and body.count("<details>") == body.count("</details>") == len(ALL)
        assert len(weekly.render_body(result, {}, reports)) > weekly.MAX_BODY

    def test_the_real_catalogue_can_be_judged(self, tmp_path):
        proc = subprocess.run([sys.executable, "scripts/weekly_price_update.py", "judge", "--work", str(tmp_path)],
                              cwd=project_root, capture_output=True, text=True, timeout=300)
        assert proc.returncode == 0, proc.stderr[-2000:]
        data = json.loads((tmp_path / "judge.json").read_text())
        assert "audit" not in data["errors"] and isinstance(data["drift"], list)


BOT = weekly.BOT_EMAIL


class TestPublish:
    states = dict.fromkeys(ALL, "updated")

    def pull(self, number, branch, author="app/github-actions", files=("data/exchange_rates.json",), emails=(BOT,),
             fork=False):
        return ({"number": number, "headRefName": branch, "author": {"login": author}, "isCrossRepository": fork},
                {"files": [{"path": f} for f in files], "commits": [{"authors": [{"email": e}]} for e in emails]})

    def run_close(self, monkeypatch, pulls, states=None):
        closed = []

        def gh(*args, check=True):
            if args[:2] == ("pr", "list"):
                return json.dumps([p[0] for p in pulls])
            if args[:2] == ("pr", "view"):
                return json.dumps(next(p[1] for p in pulls if str(p[0]["number"]) == args[2]))
            assert args[:2] == ("pr", "close")
            closed.append(int(args[2]))
            return ""
        monkeypatch.setattr(weekly, "gh", gh)
        notes = weekly.close_older("https://example.com/9", "ci/weekly-price-update-now", states or self.states)
        return closed, notes

    def test_closes_only_its_own_older_changes(self, monkeypatch):
        closed, _ = self.run_close(monkeypatch, [
            self.pull(1, "ci/weekly-price-update-20261221-5"),
            self.pull(2, "ci/refresh-exchange-rates-20261221"),
            self.pull(3, "ci/weekly-price-update-now"),
            self.pull(4, "feature/mine", author="someone"),
            self.pull(5, "ci/refresh-exchange-rates-x", author="someone"),
            self.pull(6, "ci/refresh-exchange-rates-y", fork=True),
            self.pull(7, "ci/sync-develop-20261221"),
            self.pull(8, "dependabot/pip/x", author="app/dependabot"),
        ])
        assert closed == [1, 2]

    def test_leaves_a_change_open_that_a_person_worked_on(self, monkeypatch):
        closed, notes = self.run_close(monkeypatch, [
            self.pull(1, "ci/retire-models-20261221", files=("src/services/x_pricing.py",), emails=(BOT, "me@example.com"))])
        assert closed == [] and "someone added commits" in notes[0]

    def test_leaves_a_change_open_that_holds_a_part_this_week_lacks(self, monkeypatch):
        pulls = [self.pull(1, "ci/weekly-price-update-1", files=("data/exchange_rates.json", "data/quality_scores.json")),
                 self.pull(2, "ci/refresh-quality-scores-1", files=("data/quality_scores.json",))]
        closed, _ = self.run_close(monkeypatch, pulls, {**self.states, "refresh-exchange-rates": "unavailable"})
        assert closed == [2]

    def _publish(self, repo, monkeypatch, files, count):
        remote = repo.parent / "remote.git"
        git(repo.parent, "init", "-q", "--bare", str(remote))
        git(repo, "remote", "add", "origin", str(remote))
        work = repo.parent / "out"
        work.mkdir()
        head = git(repo, "rev-parse", "HEAD").strip()
        (work / "result.json").write_text(json.dumps({"date": "2026-12-28", "head": head, "files": files,
                                                      "parts": self.states, "judgment_count": count}))
        (work / "judgment.md").write_text("decide")
        calls = []
        monkeypatch.setattr(weekly, "ROOT", repo)
        monkeypatch.setattr(weekly, "gh", lambda *a, check=True: calls.append(a) or {
            ("pr", "create"): "https://example.com/9", ("pr", "list"): "[]"}.get(a[:2], ""))
        notes = weekly.publish(work, "77-1")
        return [c[:2] for c in calls], notes, git(remote, "branch", "--format=%(refname:short)").split()

    def test_opens_one_pull_request_and_starts_its_checks(self, repo, monkeypatch):
        calls, _, branches = self._publish(repo, monkeypatch, ["data/exchange_rates.json"], 0)
        assert branches == ["ci/weekly-price-update-20261228-77-1"]
        assert calls == [("pr", "create"), ("workflow", "run"), ("pr", "list")]

    def test_decisions_are_reported_even_without_a_change(self, repo, monkeypatch):
        calls, notes, branches = self._publish(repo, monkeypatch, [], 2)
        assert branches == [] and ("pr", "create") not in calls and ("issue", "create") in calls
        assert "no pull request this week" in notes[0]


def test_workflow_builds_without_a_token_and_turns_red_only_after_publishing():
    yaml = pytest.importorskip("yaml")
    wf = yaml.safe_load((project_root / ".github" / "workflows" / "price-audit.yml").read_text(encoding="utf-8"))
    job = wf["jobs"]["weekly-update"]
    steps = job["steps"]
    assert steps[0]["with"]["ref"] == "develop"
    names = [s.get("name", "") for s in steps]
    build_at, publish_at, fail_at = (next(i for i, n in enumerate(names) if n.startswith(p))
                                     for p in ("Build and test", "Open the week", "Fail the run"))
    assert build_at < publish_at < fail_at
    assert "env" not in steps[build_at] and "GH_TOKEN" in steps[publish_at]["env"]
    assert wf["permissions"] == {"contents": "read"}, "only the job that needs it may write"
    ci = yaml.safe_load((project_root / ".github" / "workflows" / "ci-cd.yml").read_text(encoding="utf-8"))
    assert "refs/heads/master" in ci["jobs"]["deploy_fly"]["if"], "starting the checks on a branch must never deploy"
