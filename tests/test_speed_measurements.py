"""Measured speeds (v1.97.0): what the server serves, and that the test can't overspend or start itself."""
import asyncio
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, patch

import httpx
import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))
sys.path.insert(0, str(project_root / "scripts"))

import measure_speeds as ms  # noqa: E402
from src.models.pricing import PricingMetrics  # noqa: E402
from src.services import speed_measurements as speeds  # noqa: E402
from src.services.base_provider import BasePricingProvider  # noqa: E402
from src.services.dispatch_executors import (  # noqa: E402
    EXECUTABLE_PROVIDERS, ExecutorError, StreamEvent, get_executor,
)
from src.services.pricing_aggregator import PricingAggregatorService  # noqa: E402

TODAY = date(2026, 12, 29)
WORKFLOWS = project_root / ".github" / "workflows"


def _pm(name="claude-opus-5-6", provider="Anthropic", cost=1e-05, **kw):
    kw = {"throughput": 75.0, "latency_ms": 350.0, **kw}
    return PricingMetrics(
        model_name=name, provider=provider, cost_per_input_token=cost, cost_per_output_token=cost, **kw)


def _entry(**kw):
    return {"latency_ms": 900, "throughput": 61.5, "tests": 5, "measured_on": TODAY.isoformat(), **kw}


# ── What the server serves ───────────────────────────────────────────────────

class TestAttach:
    def _attach(self, tmp_path, entry, model=None, provider="Anthropic"):
        path = tmp_path / "speeds.json"
        path.write_text(json.dumps({"measurements": {provider: {"claude-opus-5-6": entry}}}), encoding="utf-8")
        model = model or _pm()
        with patch.object(speeds, "speeds_path", return_value=path):
            speeds.attach_speeds([model], TODAY)
        return model

    def test_a_measured_speed_has_its_date_and_test_count(self, tmp_path):
        m = self._attach(tmp_path, _entry())
        assert (m.measured_latency_ms, m.measured_throughput) == (900, 61.5)
        assert m.model_dump()["speed_measurement"] == {"measured_on": "2026-12-29", "tests": 5}

    @pytest.mark.parametrize("entry", [
        _entry(measured_on=(TODAY - timedelta(days=speeds.MAX_AGE_DAYS + 1)).isoformat()),
        _entry(measured_on=(TODAY + timedelta(days=1)).isoformat()),
        _entry(tests=speeds.MIN_TESTS - 1),
        _entry(latency_ms=None),
        {},
    ])
    def test_old_thin_or_broken_measurements_leave_the_estimate(self, tmp_path, entry):
        m = self._attach(tmp_path, entry)
        assert m.speed_source_kind == "estimate" and (m.latency_ms, m.throughput) == (350.0, 75.0)
        assert "speed_measurement" not in m.model_dump()

    def test_another_host_keeps_its_own_speed(self, tmp_path):
        assert self._attach(tmp_path, _entry(), _pm(provider="Amazon Bedrock")).speed_source_kind == "estimate"

    def test_a_missing_file_leaves_estimates(self, tmp_path):
        m = _pm()
        with patch.object(speeds, "speeds_path", return_value=tmp_path / "none.json"):
            speeds.attach_speeds([m], TODAY)
        assert m.speed_source_kind == "estimate"

    def test_the_catalogue_serves_measured_speeds(self, tmp_path):
        path = tmp_path / "speeds.json"
        today = speeds.datetime.now(speeds.UTC).date().isoformat()
        path.write_text(json.dumps({"measurements": {"Anthropic": {"claude-opus-5-6": _entry(measured_on=today)}}}))
        with patch.object(BasePricingProvider, "_fetch_live_model_ids", new=AsyncMock(return_value=None)), \
                patch.object(speeds, "speeds_path", return_value=path):
            models, _ = asyncio.run(PricingAggregatorService().get_pricing_by_provider_async("anthropic"))
        assert [m.model_name for m in models if m.speed_source_kind == "measured"] == ["claude-opus-5-6"]

    def test_the_committed_file_is_usable(self):
        doc = json.loads(speeds.DEFAULT_SPEEDS_PATH.read_text(encoding="utf-8"))
        assert "first word" in doc["method"]
        for provider, entries in doc["measurements"].items():
            assert provider in EXECUTABLE_PROVIDERS
            for entry in entries.values():
                date.fromisoformat(entry["measured_on"])
                assert entry["tests"] >= speeds.MIN_TESTS and entry["latency_ms"] > 0 and entry["throughput"] > 0


# ── Nothing is sent until it is switched on ──────────────────────────────────

ON = {ms.LIMIT_ENV: "10", "SPEED_TEST_ANTHROPIC_API_KEY": "test-key-value"}


class TestSwitchedOff:
    @pytest.mark.parametrize("env,runs", [
        ({}, 1),
        ({"SPEED_TEST_ANTHROPIC_API_KEY": "k"}, 1),
        ({**ON, ms.LIMIT_ENV: "0"}, 1),
        ({**ON, ms.LIMIT_ENV: "-5"}, 1),
        ({**ON, ms.LIMIT_ENV: "ten"}, 1),
        ({**ON, ms.LIMIT_ENV: "nan"}, 1),
        ({**ON, ms.LIMIT_ENV: "inf"}, 1),
        ({**ON, ms.LIMIT_ENV: "10.01"}, 1),
        (ON, 6),
        (ON, 0),
        ({ms.LIMIT_ENV: "10", "SPEED_TEST_ANTHROPIC_API_KEY": " "}, 1),
        # The server's own keys are not test keys
        ({ms.LIMIT_ENV: "10", "ANTHROPIC_API_KEY": "k", "OPENAI_API_KEY": "k", "GOOGLE_API_KEY": "k"}, 1),
    ])
    def test_nothing_is_sent(self, tmp_path, capsys, env, runs):
        with patch.object(ms, "run_tests", new=AsyncMock()) as sent:
            assert ms.main(["--run", "--runs-this-month", str(runs), "--out", str(tmp_path / "x.json")], env) == 0
        sent.assert_not_called()
        assert "Nothing was sent" in capsys.readouterr().out

    def test_without_run_it_only_prints_the_plan(self, capsys):
        with patch.object(ms, "run_tests", new=AsyncMock()) as sent, \
                patch.object(ms, "load_targets", new=AsyncMock(return_value=([ms.Target(_pm())], []))):
            ms.main([], ON)
        sent.assert_not_called()
        assert "Nothing was sent" in capsys.readouterr().out

    def test_the_server_never_times_a_model(self):
        for path in [*(project_root / "src").rglob("*.py"), *(project_root / "mcp").rglob("*.py")]:
            text = path.read_text(encoding="utf-8")
            assert "import measure_speeds" not in text and "SPEED_TEST_" not in text, path

    def test_only_the_speed_test_workflow_can_run_it(self):
        assert [p.name for p in sorted(WORKFLOWS.glob("*.yml"))
                if "measure_speeds.py" in p.read_text(encoding="utf-8")] == ["speed-test.yml"]

    def test_the_workflow_is_off_by_default_and_uses_test_keys_only(self):
        text = (WORKFLOWS / "speed-test.yml").read_text(encoding="utf-8")
        assert "if: vars.SPEED_TEST_MONTHLY_LIMIT_USD != '' && github.run_attempt == 1" in text
        triggers = text.split("\non:", 1)[1].split("\npermissions:", 1)[0]
        assert set(re.findall(r"^  (\w+):", triggers, re.M)) == {"schedule", "workflow_dispatch"}
        used = set(re.findall(r"secrets\.(\w+)", text))
        assert used == {"GITHUB_TOKEN"} | {ms.key_env(p) for p in ms.MODELS}
        assert '--runs-this-month "$RUNS"' in text and "ref: develop" in text and "--base develop" in text


# ── The money ────────────────────────────────────────────────────────────────

class FakeExecutor:
    """Stands in for a provider; each request plays the next script."""

    def __init__(self, script, clock, calls):
        self.script, self.clock, self.calls = script, clock, calls

    async def stream(self, request, api_key):
        self.calls.append((request.model, api_key, request.max_tokens))
        for step in self.script:
            if isinstance(step, Exception):
                raise step
            wait, event = step
            self.clock.now += wait
            yield event


class Clock:
    now = 0.0

    def __call__(self):
        return self.now


GOOD = [(0.5, StreamEvent("delta", text="A")), (1.0, StreamEvent("delta", text=" b")),
        (0.5, StreamEvent("usage", input_tokens=20, output_tokens=300))]


def _run(targets, script, limit, keys=None):
    clock, calls, budget = Clock(), [], ms.Budget(limit)
    keys = keys or {"Anthropic": "test-key-value"}
    asyncio.run(ms.run_tests(targets, keys, budget, clock=clock,
                             executor_factory=lambda spec, timeout_s: FakeExecutor(script, clock, calls)))
    return calls, budget


class TestMoney:
    def test_each_run_gets_a_fifth_of_the_month(self):
        assert ms.run_budget({ms.LIMIT_ENV: "10"}, 5) == 2.0

    def test_five_good_tests(self):
        target = ms.Target(_pm())
        calls, budget = _run([target], GOOD, 2.0)
        assert len(calls) == 5 and calls[0] == ("claude-opus-5-6", "test-key-value", ms.MAX_OUTPUT_TOKENS)
        assert target.latencies == pytest.approx([500.0] * 5) and target.throughputs == pytest.approx([150.0] * 5)
        assert budget.spent == pytest.approx(5 * 320 * 1e-05)

    @pytest.mark.parametrize("limit", [0.0, 0.01, 0.02, 0.05])
    def test_the_worst_case_never_passes_the_limit(self, limit):
        """Every request uses all its tokens: the bill still fits."""
        full = [(1.0, StreamEvent("delta", text="A")),
                (1.0, StreamEvent("usage", input_tokens=ms.OVERHEAD_TOKENS, output_tokens=ms.MAX_OUTPUT_TOKENS))]
        targets = [ms.Target(_pm()), ms.Target(_pm("claude-sonnet-5-6"))]
        calls, budget = _run(targets, full, limit)
        billed = len(calls) * (ms.OVERHEAD_TOKENS + ms.MAX_OUTPUT_TOKENS) * 1e-05
        assert billed <= budget.spent + 1e-9 <= limit + 2e-9
        assert len(calls) < 10

    @pytest.mark.parametrize("script,charged", [
        ([ExecutorError("auth_error", 401)], False),
        ([ExecutorError("rate_limited", 429)], False),
        ([ExecutorError("server_error", 500)], True),
        ([ExecutorError("timeout")], True),
        ([GOOD[0], ExecutorError("server_error", 200)], True),
        ([GOOD[0]], True),  # no token count reported
    ])
    def test_a_failed_request_costs_its_worst_case_unless_it_was_refused(self, script, charged):
        target = ms.Target(_pm())
        calls, budget = _run([target], script, 2.0)
        assert len(calls) == ms.MAX_FAILURES and target.latencies == []
        assert budget.spent == pytest.approx(ms.MAX_FAILURES * target.worst_case if charged else 0.0)

    def test_thinking_without_an_answer_is_charged_but_not_a_speed(self):
        target = ms.Target(_pm())
        _, budget = _run([target], [(9.0, StreamEvent("usage", input_tokens=20, output_tokens=1500))], 2.0)
        assert target.latencies == [] and budget.spent == pytest.approx(2 * 1520 * 1e-05)

    def test_a_provider_that_bills_past_its_limit_ends_the_run(self):
        script = [GOOD[0], (1.0, StreamEvent("usage", input_tokens=20, output_tokens=10**6))]
        calls, _ = _run([ms.Target(_pm())], script, 2.0)
        assert len(calls) == 1

    def test_the_whole_plan_fits_the_ten_dollar_limit(self):
        with patch.object(BasePricingProvider, "_fetch_live_model_ids", new=AsyncMock(return_value=None)):
            targets, left_out = asyncio.run(ms.load_targets())
        assert left_out == [] and len(targets) == 19
        assert ms.TESTS_PER_MODEL * sum(t.worst_case for t in targets) < ms.MAX_MONTHLY_LIMIT_USD / ms.RUNS_PER_MONTH

    def test_unpriced_and_restricted_models_are_left_out(self):
        listed = {"Anthropic": ("claude-mythos-5-2", "claude-unknown-99")}
        with patch.object(BasePricingProvider, "_fetch_live_model_ids", new=AsyncMock(return_value=None)):
            targets, left_out = asyncio.run(ms.load_targets(listed))
        assert targets == [] and len(left_out) == 2


def test_through_the_real_streaming_client():
    """The request a provider gets, and a real event stream read back."""
    sent = []

    def provider(request):
        sent.append(request)
        events = [
            {"type": "message_start", "message": {"usage": {"input_tokens": 20}}},
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Cold"}},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn"}, "usage": {"output_tokens": 300}},
        ]
        return httpx.Response(200, text="".join(f"data: {json.dumps(e)}\n\n" for e in events))

    target, budget = ms.Target(_pm()), ms.Budget(2.0)
    asyncio.run(ms.run_tests([target], {"Anthropic": "test-key-value"}, budget, executor_factory=lambda spec, timeout_s:
                             get_executor(spec, timeout_s, transport=httpx.MockTransport(provider))))
    assert len(sent) == len(target.latencies) == 5
    body = json.loads(sent[0].content)
    assert (body["model"], body["max_tokens"], body["stream"]) == ("claude-opus-5-6", ms.MAX_OUTPUT_TOKENS, True)
    assert sent[0].headers["x-api-key"] == "test-key-value"
    assert budget.spent == pytest.approx(5 * 320 * 1e-05)


class TestFile:
    def _main(self, tmp_path, script):
        out, clock, calls = tmp_path / "speeds.json", Clock(), []
        old = {"Anthropic": {"claude-opus-5-6": _entry(measured_on="2020-01-01")}}
        out.write_text(json.dumps({"method": "m", "measurements": old}), encoding="utf-8")
        before = out.read_text(encoding="utf-8")
        real = ms.run_tests

        async def run(targets, keys, budget):
            await real(targets, keys, budget, clock=clock,
                       executor_factory=lambda spec, timeout_s: FakeExecutor(script, clock, calls))
        loaded = AsyncMock(return_value=([ms.Target(_pm("claude-sonnet-5-6"))], []))
        with patch.object(ms, "run_tests", new=run), patch.object(ms, "load_targets", new=loaded):
            assert ms.main(["--run", "--runs-this-month", "1", "--out", str(out)], ON) == 0
        assert list(loaded.call_args.args[0]) == ["Anthropic"]  # only providers with a key
        return before, out.read_text(encoding="utf-8")

    def test_new_speeds_are_written_and_old_ones_dropped(self, tmp_path, capsys):
        _, after = self._main(tmp_path, GOOD)
        entry = json.loads(after)["measurements"]["Anthropic"]
        assert list(entry) == ["claude-sonnet-5-6"]
        assert {k: entry["claude-sonnet-5-6"][k] for k in ("latency_ms", "throughput", "tests")} == {
            "latency_ms": 500, "throughput": 150.0, "tests": 5}
        assert "test-key-value" not in after + capsys.readouterr().out

    def test_a_failed_run_changes_nothing(self, tmp_path, capsys):
        before, after = self._main(tmp_path, [ExecutorError("auth_error", 401)])
        assert before == after and "auth_error" in capsys.readouterr().out
