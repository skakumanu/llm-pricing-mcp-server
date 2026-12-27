"""`npx -y llm-pricing-mcp pick` (npm 1.2.0) against a local server that answers GET /pick with the real rule."""
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.models.pricing import PerformanceMetrics  # noqa: E402
from src.services import pick as rule  # noqa: E402

PKG_DIR = project_root / "npm" / "llm-pricing-mcp"
BRIDGE = PKG_DIR / "bin" / "llm-pricing-mcp.js"
TEST = json.loads((project_root / "data" / "task_costs.json").read_text(encoding="utf-8"))["tests"][0]

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


def _model(name, provider, price_in, price_out, **extra):
    return {"model_name": name, "provider": provider, "cost_per_input_token": price_in / 1e6,
            "cost_per_output_token": price_out / 1e6, "quality_score": None, **extra}


def _published():
    about = {k: TEST[k] for k in ("test", "measures", "credit", "url", "published_on")}
    return [_model(r["model_name"], r["provider"], *r["price_per_1m"], task_costs=[
        {**about, "levels": [{"effort": e, **level} for e, level in r["levels"].items()]}]) for r in TEST["results"]]


def _entry(model):
    """A catalogue entry, with the fields that these tests leave out because the answer never shows them."""
    costs = [{"cost_basis": "x", "score_meaning": "x", **t} for t in model.get("task_costs") or []]
    access = {"note": "x", "source": "x", "as_of": "2026-01-01", **model["access"]} if model.get("access") else None
    return PerformanceMetrics(**{**model, "speed_source_kind": "estimate", "task_costs": costs or None, "access": access})


@pytest.fixture
def serve():
    servers, seen = [], []

    def start(models, status=200):
        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                seen.append((self.path, dict(self.headers)))
                asked = dict(parse_qsl(urlsplit(self.path).query))
                limits = {name: float(asked[name]) for name in ("max_cost", "min_score") if name in asked}
                found = rule.answer([_entry(m) for m in models],
                                    rule.reading_for(asked["kind"], asked.get("level"), asked.get("topic")), **limits)
                self.send_response(status if found else 503)
                self.end_headers()
                body = {"results": found.results, "text": found.text} if found else {"detail": rule.no_figures(asked["kind"])}
                self.wfile.write(json.dumps(body).encode())

            def log_message(self, *args):
                pass

        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return f"http://127.0.0.1:{server.server_port}/mcp"

    start.seen = seen
    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


def pick(url, *args, key=None, bridge=BRIDGE):
    env = {**os.environ, "LLM_PRICING_MCP_URL": url}
    env.pop("LLM_PRICING_API_KEY", None)
    if key:
        env["LLM_PRICING_API_KEY"] = key
    return subprocess.run(["node", str(bridge), "pick", *args], capture_output=True, text=True, encoding="utf-8",
                          timeout=20, env=env, stdin=subprocess.DEVNULL)


def answer(url, *args):
    result = pick(url, *args, "--json")
    return result.returncode, json.loads(result.stdout)[0]


def test_every_step_scores_higher_than_all_cheaper_options(serve):
    code, got = answer(serve(_published()))
    options = [(level["cost_usd"], level["score"]) for r in TEST["results"] for level in r["levels"].values()]
    expected = sorted({(c, s) for c, s in options if not any(c2 <= c and s2 >= s and (c2, s2) != (c, s)
                                                             for c2, s2 in options)})
    assert code == 0 and [(s["cost"], s["score"]) for s in got["steps"]] == expected


def test_without_limits_it_picks_the_cheapest_near_the_top_score(serve):
    _, got = answer(serve(_published()))
    top = got["steps"][-1]["score"]
    near = [s for s in got["steps"] if s["score"] >= 0.9 * top]
    assert got["pick"]["cost"] == min(s["cost"] for s in near)
    assert got["pick"]["effort"] in ("low", "medium", "high", "xhigh", "max")


def test_limits_change_the_pick(serve):
    url = serve(_published())
    _, budget = answer(url, "--max-cost", "1")
    assert budget["pick"]["cost"] <= 1
    assert budget["pick"]["score"] == max(s["score"] for s in budget["steps"] if s["cost"] <= 1)
    _, floor = answer(url, "--min-score=45")
    assert floor["pick"]["cost"] == min(s["cost"] for s in floor["steps"] if s["score"] >= 45)


def test_nothing_fits_is_said_plainly(serve):
    result = pick(serve(_published()), "--max-cost", "0.01")
    assert result.returncode == 1 and "Nothing fits those limits" in result.stdout


def test_restricted_models_are_left_out(serve):
    secret = _model("closed-model", "Maker", 1, 1, quality_score=99, access={"status": "restricted"},
                    task_costs=[{**{k: TEST[k] for k in ("test", "measures", "credit", "url", "published_on")},
                                 "levels": [{"effort": "low", "cost_usd": 0.01, "score": 99}]}])
    url = serve(_published() + [secret, _model("open-model", "Maker", 1, 1, quality_score=70)])
    for kind in ("coding", "general"):
        result = pick(url, kind)
        assert result.returncode == 0 and "closed-model" not in result.stdout


def test_two_tests_are_never_mixed(serve):
    other = _model("elsewhere", "Maker", 1, 1, task_costs=[
        {"test": "Other test", "measures": "x", "credit": "y", "url": "https://example.com", "published_on": "2026-01-01",
         "levels": [{"effort": "low", "cost_usd": 0.01, "score": 99}]}])
    results = json.loads(pick(serve(_published() + [other]), "--json").stdout)
    assert [r["test"] for r in results] == [TEST["test"], "Other test"]
    assert "elsewhere" not in json.dumps(results[0])


def test_the_answer_names_its_source_and_limits(serve):
    out = pick(serve(_published())).stdout
    for text in (TEST["test"], TEST["credit"], TEST["url"], TEST["published_on"], f"{len(TEST['results'])} models",
                 "Anthropic makes some of the models", "Your own tasks will cost something else"):
        assert text in out


def test_general_gives_no_effort_level_and_says_why(serve):
    models = [_model("small", "A", 0.1, 0.5, quality_score=80), _model("big", "B", 4, 20, quality_score=87),
              _model("worse", "C", 5, 25, quality_score=60), _model("unscored", "D", 0.01, 0.01),
              _model("free", "E", 0, 0, quality_score=88)]
    url = serve(models)
    code, got = answer(url, "general")
    assert code == 0 and got["pick"]["model"] == "small" and [s["model"] for s in got["steps"]] == ["small", "big"]
    assert "No effort level here" in pick(url, "general").stdout


def test_it_asks_one_public_address_and_never_sends_the_key(serve):
    key = "-".join(["test", "pick", "key"])
    result = pick(serve(_published()), key=key)
    path, headers = serve.seen[0]
    assert len(serve.seen) == 1 and path == "/pick?kind=coding"
    assert key not in str(headers) + result.stdout + result.stderr


@pytest.mark.parametrize("args", [["--bogus"], ["--max-cost"], ["--max-cost", "cheap"], ["--min-score", "-1"]])
def test_wrong_options_show_the_help(serve, args):
    result = pick(serve([]), *args)
    assert result.returncode == 2 and "--max-cost <usd>" in result.stderr and not result.stdout


def test_server_trouble_is_one_plain_line(serve):
    down = pick(serve(_published(), status=500))
    older = pick(serve(_published(), status=404))
    empty = pick(serve([]))
    for result, text in ((down, "HTTP 500"), (older, "needs version 1.120.0 or later"), (empty, "no published costs")):
        assert result.returncode == 1 and text in result.stderr and "    at " not in result.stderr


def test_the_front_page_shows_the_real_output(serve):
    out = pick(serve(_published())).stdout.rstrip("\n")
    readme = (project_root / "README.md").read_text(encoding="utf-8")
    assert re.search(r"<!-- command output:[^>]*-->\n```text\n(.*?)\n```", readme, re.S).group(1) == out

@pytest.mark.skipif(shutil.which("npm") is None, reason="npm is not installed")
def test_the_packed_package_answers(serve, tmp_path):
    """Run what npm would publish: a file missing from the package only fails there."""
    npm = shutil.which("npm")
    subprocess.run([npm, "pack", "--pack-destination", str(tmp_path)], cwd=PKG_DIR, check=True, capture_output=True,
                   timeout=60)
    with tarfile.open(next(tmp_path.glob("*.tgz"))) as packed:
        packed.extractall(tmp_path)
    bridge = tmp_path / "package" / "bin" / "llm-pricing-mcp.js"
    assert "Start with" in pick(serve(_published()), bridge=bridge).stdout


def _mixed():
    return _published() + [_model("small", "A", 0.1, 0.5, quality_score=80), _model("big", "B", 4, 20, quality_score=87)]


@pytest.mark.parametrize("words", ["fix a bug in my python script", "Refactor my React app", "build a website", "C# unit tests",
                                   "zip code lookup in python", "coding a snake game"])
def test_words_that_clearly_name_code_get_the_coding_figures(serve, words):
    code, got = answer(serve(_mixed()), *words.split())
    assert code == 0 and got["kind"] == "coding" and got["read_as"] == "coding" and got["asked"] == words


@pytest.mark.parametrize("words,read_as", [
    ("write a sales email", "general"), ("translate to French", "general"), ("general advice on python", "general"),
    ("a 3d logo", "unclear"), ("blog about 3d printing", "unclear"), ("write an email with python", "unclear"), ("write a script", "unclear"),
    ("dress code for a wedding", "unclear"), ("remove rust from my car", "unclear"), ("medical coding", "unclear"),
    ("react to a complaint", "unclear"), ("ein Gedicht", "unclear")])
def test_all_other_words_never_get_the_coding_figures(serve, words, read_as):
    url = serve(_mixed())
    code, got = answer(url, *words.split())
    assert code == 0 and got["kind"] == "general" and got["read_as"] == read_as and got["pick"]["model"] == "small"
    out = pick(url, *words.split()).stdout
    assert "There are no test results here for this kind of work." in out and TEST["test"] not in out
    assert "run: npx -y llm-pricing-mcp pick coding" in out


@pytest.mark.parametrize("words,level,start", [
    ("deep research", "demanding", "big"), ("summarize a contract", "demanding", "big"), ("write a sales email", "everyday", "small"),
    ("translate to French", "everyday", "small"), ("a meeting", None, None), ("legal advice on python", None, None)])
def test_the_answer_follows_how_hard_the_work_is(serve, words, level, start):
    url = serve(_mixed())
    _, got = answer(url, *words.split())
    out = pick(url, *words.split()).stdout
    assert got.get("level") == level
    if level:
        assert got["pick"]["model"] == start and "strongest" not in got
        assert f"Our rule of thumb: this is {level} work" in out and f"Start with {start} " in out
    else:
        assert (got["pick"]["model"], got["strongest"]["model"]) == ("small", "big")
        assert "Low cost:  small" in out and "Strongest: big" in out and "rule of thumb" not in out


def test_a_limit_wins_over_the_rule_of_thumb(serve):
    url = serve(_mixed())
    assert answer(url, "deep", "research", "--max-cost", "1")[1]["pick"]["model"] == "small"
    assert "strongest" not in answer(url, "general", "--max-cost", "1")[1]


@pytest.mark.parametrize("words", ["make a video", "design a logo", "image generation", "edit photos"])
def test_making_pictures_or_sound_is_said_to_be_missing(serve, words):
    url = serve(_mixed())
    code, got = answer(url, *words.split())
    assert code == 1 and got["kind"] == "media" and got["pick"] is None
    assert "No answer: this command covers models that write text." in pick(url, *words.split()).stdout


@pytest.mark.parametrize("words", ["describe an image", "write a video script", "create a video summary"])
def test_text_about_pictures_gets_the_general_answer(serve, words):
    assert answer(serve(_mixed()), *words.split())[1]["kind"] == "general"


@pytest.mark.parametrize("words,page", [("deep research", "chat/search"), ("write a novel", "creative-writing"), ("a contract", "document")])
def test_some_work_links_to_a_public_board(serve, words, page):
    url = serve(_mixed())
    assert page in answer(url, *words.split())[1]["board"]["url"] and page in pick(url, *words.split()).stdout


def test_answers_without_test_results_point_to_ask(serve):
    url = serve(_mixed())
    for words in ("general", "3d", "write a sales email"):
        out = pick(url, *words.split()).stdout
        assert "This sends your question to the server:" in out and 'llm-pricing-mcp ask "your question"' in out
    assert "llm-pricing-mcp ask" not in pick(url, "coding").stdout


@pytest.mark.parametrize("words", ["3d", "3D", "for 3d", "design a bracket in CAD", "a castle in Blender", "3d print a vase"])
def test_3d_work_gets_links_and_prices_but_no_pick(serve, words):
    url = serve(_mixed())
    code, got = answer(url, *words.split())
    assert code == 0 and got["kind"] == "3d" and got["pick"] is None and "steps" not in got
    assert [p["model"] for p in got["prices"]] == ["small", "big"]
    out = pick(url, *words.split()).stdout
    assert "Start with" not in out and TEST["test"] not in out and "This is not a 3D ranking." in out
    assert all(b["url"].startswith("https://") and b["url"] in out for b in got["boards"]) and len(got["boards"]) == 2


@pytest.mark.parametrize("words,kind", [("python script for blender", "coding"), ("coding a 3d game", "coding"),
                                        ("general 3d advice", "general"), ("a 3d logo", "general")])
def test_words_beside_3d_keep_their_reading_and_point_to_the_3d_answer(serve, words, kind):
    url = serve(_mixed())
    assert answer(url, *words.split())[1]["kind"] == kind
    assert "run: npx -y llm-pricing-mcp pick 3d" in pick(url, *words.split()).stdout
    assert "pick 3d" not in pick(url, "fix", "a", "python", "bug").stdout


def test_limits_apply_to_the_3d_prices(serve):
    url = serve(_mixed())
    assert [p["model"] for p in answer(url, "3d", "--max-cost", "1")[1]["prices"]] == ["small"]
    assert [p["model"] for p in answer(url, "3d", "--min-score", "85")[1]["prices"]] == ["big"]
    none = pick(url, "3d", "--max-cost", "0.01")
    assert none.returncode == 1 and "No model here fits those limits." in none.stdout and "https://" in none.stdout
    empty = pick(serve([]), "3d")
    assert empty.returncode == 1 and "no priced models" in empty.stderr


def test_the_3d_list_is_the_top_ten_by_quality(serve):
    models = [_model(f"m{i}", "A", 1 + i, 1 + i, quality_score=50 + i) for i in range(12)]
    models.append(_model("closed", "A", 1, 1, quality_score=99, access={"status": "restricted"}))
    _, got = answer(serve(models), "3d")
    assert [p["model"] for p in got["prices"]] == [f"m{i}" for i in range(2, 12)]


def test_words_are_shown_and_their_reading_is_explained(serve):
    url = serve(_mixed())
    out = pick(url, "fix a python bug").stdout
    assert out.startswith('You asked about: fix a python bug\nRead as coding work, because of "fix a python bug", "python".')
    assert "Figures used: one published coding test. It did not test your own task." in out
    assert "\x1b" not in pick(url, "3d\x1b[31m\x07 scene").stdout


def test_words_are_never_sent(serve):
    pick(serve(_mixed()), "secret", "project", "falcon")
    path, headers = serve.seen[0]
    assert len(serve.seen) == 1 and path == "/pick?kind=unclear" and "falcon" not in str(headers).lower()


def test_no_words_or_one_kind_answers_as_before(serve):
    url = serve(_mixed())
    plain = pick(url).stdout
    assert plain.startswith("For a coding task\n") and pick(url, "coding").stdout == plain == pick(url, "").stdout
    assert pick(url, "general").stdout.startswith("For work other than coding\n")
    assert "asked" not in answer(url)[1]


@pytest.mark.parametrize("args", [["for", "3d", "--max-cots", "1"], ["for", "3d", "-m"], ["\u2013\u2013max-cost", "1"],
                                  ["for", "3d", "\u2014max-cost", "1"], ["for", "3d", "--max-cost"]])
def test_a_mistyped_option_is_an_error_even_with_words(serve, args):
    result = pick(serve(_mixed()), *args)
    assert result.returncode == 2 and not result.stdout and not serve.seen


def test_a_limit_is_applied_or_said_to_be_missing(serve):
    url = serve(_mixed())
    notice = "A limit in plain words is not applied."
    for words in ("fix a python bug under $1", "fix a python bug under ", "3d max-cost 1", "3d for 2 dollars"):
        assert notice in pick(url, *words.split(" ")).stdout
    limited = pick(url, "for", "3d", "--max-cost", "1").stdout
    assert notice not in limited and "--max-cost 1 is read as the average price in USD per 1M tokens." in limited
    assert "USD for one attempt" in pick(url, "python", "--max-cost=1").stdout


def _small(name, provider, price_in, price_out, billions, score=None):
    return _model(name, provider, price_in, price_out, quality_score=score,
                  size={"billion_parameters": billions, "is_small": billions <= 15, "source": "https://maker.example", "read_on": "2026-12-26"})


SMALL = [
    _small("tiny", "A", 0.02, 0.02, 1.2, 40.0), _small("mid", "B", 0.05, 0.15, 8.0, 60.0), _small("top", "C", 0.1, 0.3, 14.8, 64.0),
    _small("unscored", "D", 0.01, 0.03, 3.0), _small("unpriced", "D", 0, 0, 3.0), _model("huge", "E", 0.01, 0.01, quality_score=99.0),
]


class TestSmall:
    def test_compares_small_models_only_and_counts_the_ones_without_a_score(self, serve):
        run = pick(serve(SMALL), "small")
        assert run.returncode == 0, run.stderr
        assert "Low cost:  mid from B" in run.stdout and "Strongest: top from C" in run.stdout
        assert "14.8" in run.stdout and "huge" not in run.stdout and "unpriced" not in run.stdout
        assert "1 more small listing has no quality score. The cheapest is unscored from D" in run.stdout
        assert "Models without a recorded size are left out." in run.stdout

    def test_json_and_limits(self, serve):
        run = pick(serve(SMALL), "small", "--max-cost", "0.05", "--json")
        result = json.loads(run.stdout)[0]
        assert result["kind"] == "small" and result["pick"]["model"] == "tiny" and result["pick"]["billions"] == 1.2
        assert [m["model"] for m in result["without_score"]] == ["unscored"]
        assert "score" not in result["without_score"][0]
        nothing = pick(serve(SMALL), "small", "--min-score", "90")
        assert nothing.returncode == 1 and "Nothing fits those limits." in nothing.stdout

    @pytest.mark.parametrize("words", ["small models", "Small language model"])
    def test_plain_words_for_the_same_answer(self, serve, words):
        assert pick(serve(SMALL), words).stdout.startswith("Small language models, up to 15 billion parameters")

    def test_small_with_other_words_is_read_as_words(self, serve):
        run = pick(serve(SMALL), "small", "business", "newsletter")
        assert run.stdout.startswith("You asked about: small business newsletter")

    def test_a_server_without_sizes_is_explained(self, serve):
        run = pick(serve([_model("huge", "E", 1, 1, quality_score=99.0)]), "small")
        assert run.returncode == 1 and "no priced small models" in run.stderr
