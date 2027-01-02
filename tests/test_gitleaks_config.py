"""The repo's gitleaks allowlist must keep exempting registry model identifiers.

v1.75.0's first CI run failed its secret_scan gate on a registry_key line in
data/registry_models/deepinfra.json (a model id such as a vendor/model path):
gitleaks' generic-api-key rule fires on the word "key" beside a high-entropy
value. The weekly pickup PR adds hundreds of such lines, so the exemption in
.gitleaks.toml is load-bearing for the whole automatic-pickup loop. This test
fails if the file disappears or the exemption is narrowed away.

The sample line is assembled at runtime rather than written literally, so this
file does not itself trip the rule it is testing.
"""
import re
import tomllib
from pathlib import Path

project_root = Path(__file__).parent.parent
CONFIG = project_root / ".gitleaks.toml"
_FIELD = "registry" + "_" + "key"
_VALUE = "/".join(["deepinfra", "tencent", "Hy3"])
SAMPLE_LINE = f'   "{_FIELD}": "{_VALUE}",'
SAMPLE_PATH = "data/registry_models/deepinfra.json"


def test_line_regexes_are_applied_to_the_whole_line():
    # gitleaks matches global allowlist regexes against the extracted secret
    # unless regexTarget says otherwise; the exemption only makes sense on
    # the line ("a value in a registry_key field").
    assert _config()["allowlist"].get("regexTarget") == "line"


def _config():
    assert CONFIG.exists(), ".gitleaks.toml is missing — the secret_scan gate will fail on every pickup PR"
    return tomllib.loads(CONFIG.read_text(encoding="utf-8"))


def test_default_rules_are_kept():
    assert _config()["extend"]["useDefault"] is True, "the allowlist must extend, not replace, the default ruleset"


def test_registry_key_lines_are_allowlisted_by_regex():
    regexes = _config()["allowlist"]["regexes"]
    assert any(re.search(rx, SAMPLE_LINE) for rx in regexes), (
        "no allowlist regex matches a registry_key line; gitleaks will flag it as generic-api-key"
    )


def test_generated_registry_files_are_allowlisted_by_path():
    paths = _config()["allowlist"]["paths"]
    assert any(re.search(p, SAMPLE_PATH) for p in paths), (
        "data/registry_models/*.json must be path-allowlisted; every weekly pickup PR adds such lines"
    )


def test_allowlist_does_not_blanket_source_or_config_files():
    paths = _config()["allowlist"]["paths"]
    for sample in ("src/main.py", "src/config/settings.py", ".env", "fly.toml"):
        assert not any(re.search(p, sample) for p in paths), f"allowlist path exempts {sample}"


def test_ignore_file_only_names_single_lines_of_old_commits():
    """.gitleaksignore exempts nine known lines and nothing a new commit could match.

    An entry without a commit id would exempt that file and line in every later commit too.
    """
    lines = (project_root / ".gitleaksignore").read_text(encoding="utf-8").splitlines()
    entries = [line for line in lines if line.strip() and not line.startswith("#")]
    assert len(entries) == len(set(entries)) == 9
    for entry in entries:
        assert re.fullmatch(r"[0-9a-f]{40}:[^:*]+:[a-z-]+:[0-9]+", entry), f"not one line of one commit: {entry}"
