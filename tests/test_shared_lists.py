"""v1.122.2: shared price lists, reused certificates and paged history downloads."""
import asyncio
import json
import sys
import time
from pathlib import Path
from unittest.mock import patch

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from fastapi.testclient import TestClient  # noqa: E402
from src.main import app  # noqa: E402
from src.services import base_provider, pricing_history  # noqa: E402
from src.services.base_provider import BasePricingProvider  # noqa: E402
from src.services.pricing_aggregator import PricingAggregatorService  # noqa: E402
from src.services.pricing_history import PricingHistoryService  # noqa: E402
from src.services.telemetry import MAX_ENDPOINTS, OTHER_ENDPOINTS, TelemetryService  # noqa: E402
from src.services.web_client import web_client  # noqa: E402


@pytest.fixture
def no_live_lists():
    async def none(self):
        return None

    with patch.object(BasePricingProvider, "_fetch_live_model_ids", none):
        yield


@pytest.mark.asyncio
async def test_callers_that_arrive_together_share_one_list(no_live_lists):
    service = PricingAggregatorService()
    builds = []
    finish = service._finish

    async def counted(*args, **kwargs):
        builds.append(1)
        return await finish(*args, **kwargs)

    service._finish = counted
    answers = await asyncio.gather(*(service.get_all_pricing_async(include_unconfirmed=i % 2 == 0) for i in range(8)))
    assert len(builds) == 1
    everything, confirmed = answers[0][0], answers[1][0]
    assert all(m.price_confirmed for m in confirmed)
    assert confirmed == [m for m in everything if m.price_confirmed]
    assert len(confirmed) < len(everything)

    confirmed.clear()  # each caller's list is its own
    assert answers[3][0]
    await service.get_all_pricing_async()
    assert len(builds) == 2  # nothing is kept: the next caller gets a fresh list


class _Provider(BasePricingProvider):
    async def fetch_pricing_data(self):
        return []


@pytest.mark.asyncio
async def test_a_refused_live_list_is_not_asked_for_again_at_once(monkeypatch):
    monkeypatch.setattr(BasePricingProvider, "_live_model_cache", {})
    asked = []

    def refuse(timeout):
        asked.append(timeout)
        raise RuntimeError("401")

    monkeypatch.setattr(base_provider, "web_client", refuse)
    provider = _Provider("Refusing")
    provider._live_model_api_endpoint = "https://example.com/v1/models"
    assert await provider._fetch_live_model_ids() is None
    assert await provider._fetch_live_model_ids() is None
    assert len(asked) == 1

    monkeypatch.setattr(provider, "_live_model_retry_seconds", 0)
    BasePricingProvider._live_model_cache.clear()
    await provider._fetch_live_model_ids()
    await provider._fetch_live_model_ids()
    assert len(asked) == 3


@pytest.mark.asyncio
async def test_clients_share_one_set_of_certificates():
    with patch("src.services.web_client.httpx.AsyncClient") as client:
        web_client(5.0)
        web_client(9.0)
    first, second = (c.kwargs["verify"] for c in client.call_args_list)
    assert first is second


@pytest.fixture
def history(tmp_path, monkeypatch):
    monkeypatch.setattr(pricing_history, "_PAGE_ROWS", 3)
    service = PricingHistoryService(str(tmp_path / "h.db"))

    async def fill():
        await service.initialize()
        now = time.time()
        async with pricing_history._open_db(service._db_path) as db:
            for i in range(10):
                await db.execute(pricing_history._INSERT, (now - (9 - i) * 86400, f"m{i % 2}", "p", i, i, None))
            await db.commit()

    asyncio.run(fill())
    return service


@pytest.mark.parametrize("name,days,limit", [(None, 365, 100), (None, 365, 7), ("m1", 365, 100), (None, 5, 100), ("no", 365, 9)])
def test_export_pages_give_the_same_rows_as_the_history(history, name, days, limit):
    async def read():
        pages = [p async for p in history.export_pages(name, None, days, limit)]
        return pages, (await history.get_history(name, None, days, limit))["snapshots"]

    pages, rows = asyncio.run(read())
    assert [r for p in pages for r in p] == rows
    assert all(len(p) <= 3 for p in pages)


@pytest.mark.parametrize("name,count", [("", 10), ("&model_name=no", 0)])
def test_a_json_export_of_several_pages_is_valid(history, name, count):
    with patch("src.main.get_pricing_history_service", return_value=history):
        answer = json.loads(TestClient(app).get(f"/pricing/history/export?format=json{name}").text)
    assert answer["count"] == len(answer["snapshots"]) == count


def test_later_addresses_are_counted_together():
    telemetry = TelemetryService()
    for i in range(MAX_ENDPOINTS + 50):
        telemetry.track_endpoint_request(f"/{i}", "GET", 1.0, 404)
    telemetry.track_endpoint_request("/1", "GET", 1.0)
    assert len(telemetry.endpoints) == MAX_ENDPOINTS + 1
    assert telemetry.endpoints[f"GET {OTHER_ENDPOINTS}"].call_count == 50
    assert telemetry.endpoints["GET /1"].call_count == 2
