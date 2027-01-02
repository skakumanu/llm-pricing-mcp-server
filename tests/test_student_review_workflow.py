"""The workflow that marks changes from forks as waiting for a review. It runs with the right to
write a status, so these tests keep it from ever touching what a pull request contains."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

PATH = Path(__file__).parent.parent / ".github" / "workflows" / "student-review.yml"
WORKFLOW = yaml.safe_load(PATH.read_text(encoding="utf-8"))
STEPS = WORKFLOW["jobs"]["mark"]["steps"]


def test_it_runs_nothing_from_the_pull_request():
    assert len(WORKFLOW["jobs"]) == 1 and len(STEPS) == 1
    assert "uses" not in STEPS[0]  # no checkout, and nobody else's action
    assert "${{" not in STEPS[0]["run"]  # no text from the event inside the script
    assert set(STEPS[0]["env"].values()) == {
        "${{ github.token }}", "${{ github.repository }}",
        "${{ github.event.pull_request.head.repo.full_name }}", "${{ github.event.pull_request.head.sha }}"}


def test_it_may_only_set_a_status():
    assert WORKFLOW["permissions"] == {}
    assert WORKFLOW["jobs"]["mark"]["permissions"] == {"statuses": "write"}
    triggers = WORKFLOW.get("on", WORKFLOW.get(True))  # PyYAML reads the bare key `on` as True
    assert list(triggers) == ["pull_request_target"]
    assert "synchronize" in triggers["pull_request_target"]["types"]  # a new commit needs a new review


@pytest.mark.skipif(sys.platform == "win32" or shutil.which("bash") is None, reason="needs bash")
@pytest.mark.parametrize("head, state", [
    ("owner/project", "success"), ("student/project", "pending"), ("", "pending"), ("owner/project; true", "pending")])
def test_only_a_branch_of_this_repository_skips_the_review(tmp_path, head, state):
    fake = tmp_path / "gh"
    fake.write_text('#!/bin/sh\nprintf "%s\\n" "$@"\n', encoding="utf-8")
    fake.chmod(0o755)
    env = {**os.environ, "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
           "REPO": "owner/project", "HEAD_REPO": head, "SHA": "a" * 40}
    done = subprocess.run(["bash", "-c", STEPS[0]["run"]], env=env, capture_output=True, text=True, timeout=10, check=True)
    said = done.stdout.splitlines()
    assert f"repos/owner/project/statuses/{'a' * 40}" in said
    assert f"state={state}" in said and "context=student-review" in said
