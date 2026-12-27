"""Tests for SavingsTrackerService and the /telemetry/savings endpoint."""
import sys
import time
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from fastapi.testclient import TestClient  # noqa: E402
from src.models.pricing import PricingMetrics  # noqa: E402
from src.services.recommendation_cache import RecommendationCache  # noqa: E402
from src.services.savings_tracker import SavingsTrackerService, next_choice  # noqa: E402


# ---------------------------------------------------------------------------
# SavingsTrackerService unit tests
# ---------------------------------------------------------------------------

@pytest.fixture
def db_path(tmp_path):
    return str(tmp_path / "test_savings.db")


@pytest_asyncio.fixture
async def svc(db_path):
    s = SavingsTrackerService(db_path)
    await s.initialize()
    return s


@pytest.mark.asyncio
async def test_initialize_creates_table(db_path):
    import aiosqlite
    svc = SavingsTrackerService(db_path)
    await svc.initialize()
    async with aiosqlite.connect(db_path) as db:
        async with db.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='routing_savings'"
        ) as cur:
            row = await cur.fetchone()
    assert row is not None


@pytest.mark.asyncio
async def test_record_routing_inserts_row(svc):
    await svc.record_routing(
        recommended_model="gpt-4o-mini",
        recommended_provider="openai",
        recommended_cost_per_1m=0.375,
        org_id="acme",
        api_key_tier="free",
        baseline_model="gpt-4o",
        baseline_cost_per_1m=10.0,
        task_type="chat",
    )
    result = await svc.get_savings(org_id="acme", days=1)
    assert result["total"] == 1
    assert result["records"][0]["recommended_model"] == "gpt-4o-mini"


@pytest.mark.asyncio
async def test_savings_calculated_correctly(svc):
    await svc.record_routing(
        recommended_model="cheap",
        recommended_provider="groq",
        recommended_cost_per_1m=1.0,
        baseline_model="expensive",
        baseline_cost_per_1m=10.0,
    )
    result = await svc.get_savings(days=1)
    assert result["records"][0]["savings_per_1m"] == pytest.approx(9.0)
    assert result["total_savings_per_1m"] == pytest.approx(9.0)


@pytest.mark.asyncio
async def test_no_savings_when_no_baseline(svc):
    await svc.record_routing(
        recommended_model="gpt-4o-mini",
        recommended_provider="openai",
        recommended_cost_per_1m=0.375,
    )
    result = await svc.get_savings(days=1)
    assert result["records"][0]["savings_per_1m"] is None


@pytest.mark.asyncio
async def test_org_filter(svc):
    await svc.record_routing("m1", "openai", 1.0, org_id="org-a")
    await svc.record_routing("m2", "anthropic", 2.0, org_id="org-b")

    result_a = await svc.get_savings(org_id="org-a", days=1)
    result_b = await svc.get_savings(org_id="org-b", days=1)
    result_all = await svc.get_savings(days=1)

    assert result_a["total"] == 1
    assert result_b["total"] == 1
    assert result_all["total"] == 2


@pytest.mark.asyncio
async def test_days_filter(svc):
    import aiosqlite
    # Insert a record with an old timestamp directly
    old_ts = time.time() - 40 * 86400  # 40 days ago
    async with aiosqlite.connect(svc._db_path) as db:
        await db.execute(
            "INSERT INTO routing_savings "
            "(org_id, api_key_tier, requested_at, recommended_model, recommended_provider, "
            "recommended_cost_per_1m, baseline_model, baseline_cost_per_1m, savings_per_1m, task_type) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (None, None, old_ts, "old-model", "openai", 1.0, None, None, None, None),
        )
        await db.commit()

    # Recent record
    await svc.record_routing("recent-model", "openai", 1.0)

    result_30d = await svc.get_savings(days=30)
    assert result_30d["total"] == 1  # Only the recent one

    result_60d = await svc.get_savings(days=60)
    assert result_60d["total"] == 2  # Both


@pytest.mark.asyncio
async def test_limit_parameter(svc):
    for i in range(5):
        await svc.record_routing(f"model-{i}", "openai", float(i))
    result = await svc.get_savings(days=1, limit=3)
    assert len(result["records"]) == 3
    assert result["total"] == 5


# ---------------------------------------------------------------------------
# /telemetry/savings endpoint integration tests
# ---------------------------------------------------------------------------

@pytest.fixture
def mock_savings_tracker():
    mock = MagicMock()
    mock.get_savings = AsyncMock(return_value={
        "records": [
            {
                "id": 1,
                "org_id": "acme",
                "api_key_tier": "pro",
                "requested_at": time.time(),
                "recommended_model": "gpt-4o-mini",
                "recommended_provider": "openai",
                "recommended_cost_per_1m": 0.375,
                "baseline_model": "gpt-4o",
                "baseline_cost_per_1m": 10.0,
                "savings_per_1m": 9.625,
                "task_type": "chat",
            }
        ],
        "total": 1,
        "total_savings_per_1m": 9.625,
    })
    return mock


def test_telemetry_savings_endpoint(mock_savings_tracker):
    from src.main import app
    client = TestClient(app)
    with patch("src.main.get_savings_tracker", return_value=mock_savings_tracker):
        resp = client.get(
            "/telemetry/savings?org_id=acme&days=7",
            headers={"x-api-key": "test"},
        )
    assert resp.status_code in (200, 401)
    if resp.status_code == 200:
        data = resp.json()
        assert "records" in data
        assert "total_savings_per_1m" in data


def test_telemetry_savings_no_org_filter(mock_savings_tracker):
    from src.main import app
    client = TestClient(app)
    with patch("src.main.get_savings_tracker", return_value=mock_savings_tracker):
        resp = client.get("/telemetry/savings", headers={"x-api-key": "test"})
    assert resp.status_code in (200, 401)


CUSTOMER = {"x-api-key": "cust-1-key"}


@pytest.fixture
def two_org_client(tmp_path):
    """The real app and savings store with rows for two orgs, called with org-a's customer key."""
    import asyncio
    from src.main import app
    store = SavingsTrackerService(str(tmp_path / "orgs.db"))

    async def fill():
        await store.initialize()
        await store.record_routing("model-a", "p", 1.0, org_id="org-a", baseline_cost_per_1m=3.0, ide_context="cursor")
        await store.record_routing("model-b", "p", 1.0, org_id="org-b", baseline_cost_per_1m=9.0, ide_context="copilot")
        await store.record_routing("model-c", "p", 1.0, ide_context="other")

    asyncio.run(fill())
    customer = MagicMock(id="cust-1", org_id="org-a", tier="free", billing_status=None, past_due_since=None)
    billing = MagicMock(get_customer_by_api_key=AsyncMock(
        side_effect=lambda key: customer if key == CUSTOMER["x-api-key"] else None))
    with (
        patch("src.main.settings.mcp_api_key", "operator-key"),
        patch("src.main.get_billing_service", return_value=billing),
        patch("src.main.get_savings_tracker", return_value=store),
    ):
        yield TestClient(app)


def _models(resp):
    assert resp.status_code == 200
    return {r["recommended_model"] for r in resp.json()["records"]}


@pytest.mark.parametrize("query", ["", "?org_id=org-a"])
def test_savings_report_for_a_customer_key(two_org_client, query):
    resp = two_org_client.get(f"/telemetry/savings{query}", headers=CUSTOMER)
    assert _models(resp) == {"model-a"}
    data = resp.json()
    assert (data["total"], data["total_savings_per_1m"], data["org_id"]) == (1, 2.0, "org-a")


def test_editor_report_for_a_customer_key(two_org_client):
    resp = two_org_client.get("/telemetry/ide-savings", headers=CUSTOMER)
    assert [r["ide_context"] for r in resp.json()["breakdown"]] == ["cursor"]


def test_reports_for_the_operator_key(two_org_client):
    operator = {"x-api-key": "operator-key"}
    assert _models(two_org_client.get("/telemetry/savings", headers=operator)) == {"model-a", "model-b", "model-c"}
    assert _models(two_org_client.get("/telemetry/savings?org_id=org-b", headers=operator)) == {"model-b"}
    everyone = two_org_client.get("/telemetry/ide-savings", headers=operator).json()["breakdown"]
    assert {r["ide_context"] for r in everyone} == {"cursor", "copilot", "other"}
    one = two_org_client.get("/telemetry/ide-savings?org_id=org-b", headers=operator).json()["breakdown"]
    assert [r["ide_context"] for r in one] == ["copilot"]


@pytest.mark.parametrize("path", ["/telemetry/savings", "/telemetry/ide-savings"])
def test_reports_need_a_key(two_org_client, path):
    assert two_org_client.get(path).status_code == 401


def test_every_report_with_an_org_filter_keeps_to_the_customers_org(two_org_client):
    """A new report that takes org_id has to follow the same rule, so this finds them by itself."""
    from fastapi.routing import APIRoute
    from src.main import app
    paths = [
        route.path for route in app.routes
        if isinstance(route, APIRoute) and "GET" in route.methods
        and any(p.name == "org_id" for p in route.dependant.query_params)
    ]
    assert {"/telemetry/savings", "/telemetry/ide-savings", "/usage/summary"} <= set(paths)
    for path in paths:
        resp = two_org_client.get(f"{path}?org_id=org-b", headers=CUSTOMER)
        assert resp.status_code == 403 and resp.json()["error"] == "org_mismatch", path


def test_streamed_recommendations_are_recorded_under_the_keys_org(two_org_client):
    from src.main import get_savings_tracker
    store = get_savings_tracker()
    model = PricingMetrics(model_name="m", provider="p", cost_per_input_token=1e-6, cost_per_output_token=2e-6,
                           context_window=128000)
    model.quality_score = 80
    aggregator = MagicMock(get_all_pricing_async=AsyncMock(return_value=([model], [])))
    with (
        patch.object(store, "record_routing", new=AsyncMock()) as record,
        patch("src.main.get_pricing_aggregator", new=AsyncMock(return_value=aggregator)),
        patch("src.main.enrich_models", new=AsyncMock(side_effect=lambda models: models)),
    ):
        resp = two_org_client.post("/router/recommend/stream", json={},
                                   headers={**CUSTOMER, "X-Organization-Id": "org-b"})
    assert resp.status_code == 200 and '"type": "recommendation"' in resp.text
    assert record.await_args.kwargs["org_id"] == "org-a"


# ---------------------------------------------------------------------------
# What a saving is measured against (v1.121.0)
# ---------------------------------------------------------------------------

def _priced(name, usd_per_1m, quality=80):
    m = PricingMetrics(model_name=name, provider="p", cost_per_input_token=usd_per_1m / 1e6,
                       cost_per_output_token=usd_per_1m / 1e6, context_window=128000)
    m.quality_score = quality
    return m


@pytest.mark.parametrize("others,expected", [
    ([("next", 0.65), ("dearest", 2.25)], ("next", 0.65)),
    # The same model from another host is no other choice, whichever of the two names is the plain one
    ([("databricks-pick-5-5", 0.30), ("next", 0.65)], ("next", 0.65)),
    ([("pick-5-5-20261001", 0.40), ("next", 0.65)], ("next", 0.65)),
    ([("pick-5-6", 0.65)], ("pick-5-6", 0.65)),
    ([("databricks-pick-5-5", 0.30)], None),
    ([], None),
])
def test_baseline_is_the_next_different_model(others, expected):
    found = next_choice(_priced("pick-5-5", 0.30), [_priced(*o) for o in others])
    if expected is None:
        assert found == {}
    else:
        assert found["baseline_model"] == expected[0]
        assert found["baseline_cost_per_1m"] == pytest.approx(expected[1])


@pytest.mark.parametrize("path", ["/router/recommend", "/router/recommend/stream"])
def test_both_recommend_calls_record_the_next_choice(two_org_client, path):
    from src.main import get_savings_tracker
    from src.services.router import ModelRouter
    field = [_priced("pick", 0.30), _priced("next", 0.65), _priced("dearest", 2.25)]
    aggregator = MagicMock(get_all_pricing_async=AsyncMock(return_value=(field, [])))
    same = AsyncMock(side_effect=lambda models: models)
    with (
        patch.object(get_savings_tracker(), "record_routing", new=AsyncMock()) as record,
        patch("src.main.get_pricing_aggregator", new=AsyncMock(return_value=aggregator)),
        patch("src.main.get_router", return_value=ModelRouter(aggregator)),
        patch("src.main._router_recommend_cache", RecommendationCache()),
        patch("src.main.enrich_models", new=same), patch("src.services.router.enrich_models", new=same),
    ):
        assert two_org_client.post(path, json={}, headers=CUSTOMER).status_code == 200
    kwargs = record.await_args.kwargs
    assert (kwargs["recommended_model"], kwargs["baseline_model"]) == ("pick", "next")


@pytest.mark.asyncio
async def test_average_does_not_grow_with_calls_and_skips_picks_without_a_baseline(svc):
    assert (await svc.get_savings())["avg_savings_per_1m"] is None
    for _ in range(10):
        await svc.record_routing("m", "p", 0.30, baseline_model="next", baseline_cost_per_1m=0.65)
    await svc.record_routing("m", "p", 0.30)
    result = await svc.get_savings()
    assert result["avg_savings_per_1m"] == pytest.approx(0.35)
    assert result["total_savings_per_1m"] == pytest.approx(3.5)


# ---------------------------------------------------------------------------
# ide_context tests — SavingsTrackerService
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_record_routing_stores_ide_context(svc):
    await svc.record_routing(
        recommended_model="gpt-4o-mini",
        recommended_provider="openai",
        recommended_cost_per_1m=0.375,
        ide_context="cursor",
    )
    result = await svc.get_savings(days=1)
    assert result["records"][0]["ide_context"] == "cursor"


@pytest.mark.asyncio
async def test_record_routing_ide_context_none(svc):
    await svc.record_routing(
        recommended_model="gpt-4o-mini",
        recommended_provider="openai",
        recommended_cost_per_1m=0.375,
    )
    result = await svc.get_savings(days=1)
    assert result["records"][0]["ide_context"] is None


@pytest.mark.asyncio
async def test_get_ide_breakdown_empty(svc):
    result = await svc.get_ide_breakdown(days=30)
    assert result == []


@pytest.mark.asyncio
async def test_get_ide_breakdown_groups_by_context(svc):
    await svc.record_routing("m1", "openai", 1.0, ide_context="copilot")
    await svc.record_routing("m2", "openai", 1.0, ide_context="copilot")
    await svc.record_routing("m3", "anthropic", 2.0, ide_context="cursor")

    result = await svc.get_ide_breakdown(days=1)
    by_context = {r["ide_context"]: r for r in result}

    assert by_context["copilot"]["total_decisions"] == 2
    assert by_context["cursor"]["total_decisions"] == 1


@pytest.mark.asyncio
async def test_get_ide_breakdown_for_one_org(svc):
    await svc.record_routing("m1", "openai", 1.0, org_id="org-a", ide_context="copilot")
    await svc.record_routing("m2", "openai", 1.0, org_id="org-b", ide_context="cursor")
    assert [r["ide_context"] for r in await svc.get_ide_breakdown(days=1, org_id="org-a")] == ["copilot"]


def test_ide_breakdown_response_model():
    from src.models.pricing import IDEBreakdownResponse, IDEBreakdownRecord
    record = IDEBreakdownRecord(
        ide_context="cursor",
        total_decisions=5,
        total_savings_per_1m=12.5,
        acceptance_rate=0.8,
    )
    response = IDEBreakdownResponse(
        breakdown=[record],
        days=30,
    )
    assert len(response.breakdown) == 1
    assert response.breakdown[0].ide_context == "cursor"
    assert response.breakdown[0].total_decisions == 5
    assert response.days == 30
