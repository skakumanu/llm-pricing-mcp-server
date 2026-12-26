"""One request count for all worker processes (src/services/rate_limiter.py, entrypoint.sh)."""
import asyncio
import multiprocessing
import sqlite3
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))

from src.services import rate_limiter  # noqa: E402

LIMIT = 30


def _cfg(path):
    return SimpleNamespace(rate_limit_free=LIMIT, rate_limit_pro=120, rate_limit_enterprise=600,
                           rate_limit_per_minute=60, rate_limit_shared_path=str(path) if path else None)


@pytest.fixture(autouse=True)
def _clean():
    def reset():
        rate_limiter._rate_limit_store.clear()
        if rate_limiter._shared is not None:
            rate_limiter._shared.close()
        rate_limiter._shared = None
    reset()
    yield
    reset()


def _allowed(cfg, tries, key="cust-1", tier="free"):
    async def go():
        return sum([await rate_limiter.rate_limit_allow(key, tier, cfg) for _ in range(tries)])
    return asyncio.run(go())


def _worker(path, barrier, results):
    barrier.wait()
    results.put(_allowed(_cfg(path), LIMIT * 3))


def test_two_processes_together_allow_exactly_the_limit(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    barrier, results = ctx.Barrier(2), ctx.Queue()
    workers = [ctx.Process(target=_worker, args=(tmp_path / "counts.db", barrier, results)) for _ in range(2)]
    for w in workers:
        w.start()
    total = sum(results.get(timeout=60) for _ in workers)
    for w in workers:
        w.join(timeout=60)
    assert total == LIMIT


def test_other_processes_requests_count_and_expire_after_a_minute(tmp_path):
    path = tmp_path / "counts.db"
    other = rate_limiter.SharedCounts(str(path))
    now = time.time()
    for _ in range(10):
        assert other.take("cust-1", LIMIT, now) is True
    for _ in range(5):
        assert other.take("cust-1", LIMIT, now - 61) is True  # older than the window
    other.close()
    assert _allowed(_cfg(path), LIMIT * 2) == LIMIT - 10


def test_buckets_and_tiers_stay_separate(tmp_path):
    cfg = _cfg(tmp_path / "counts.db")
    assert _allowed(cfg, 40, "a") == LIMIT
    assert _allowed(cfg, 40, "b") == LIMIT
    assert _allowed(cfg, 130, "c", "pro") == 120


def test_old_rows_are_removed(tmp_path):
    path = tmp_path / "counts.db"
    counts = rate_limiter.SharedCounts(str(path))
    now = time.time()
    counts.take("gone", LIMIT, now - 200)
    counts.take("cust-1", LIMIT, now)
    counts.close()
    db = sqlite3.connect(path)
    assert db.execute("SELECT bucket FROM hits").fetchall() == [("cust-1",)]
    db.close()


@pytest.mark.parametrize("broken", ["not a database", "missing folder"])
def test_unusable_file_counts_in_this_process(tmp_path, broken, caplog):
    path = tmp_path / "counts.db"
    if broken == "not a database":
        path.write_bytes(b"x" * 4096)
    else:
        path = tmp_path / "nowhere" / "counts.db"
    assert _allowed(_cfg(path), LIMIT * 2) == LIMIT
    assert len([r for r in caplog.records if "Shared request count not usable" in r.message]) == 1


def test_locked_file_waits_briefly_then_shares_again(tmp_path, monkeypatch):
    path = tmp_path / "counts.db"
    cfg = _cfg(path)
    assert _allowed(cfg, 10) == 10
    lock = sqlite3.connect(path, isolation_level=None)
    lock.execute("BEGIN EXCLUSIVE")
    started = time.monotonic()
    # The ten from before are remembered here too, so a fault never starts a fresh allowance.
    assert _allowed(cfg, LIMIT * 2) == LIMIT - 10
    assert time.monotonic() - started < 2
    lock.execute("ROLLBACK")
    lock.close()
    rate_limiter._shared._retry_at = 0.0
    assert _allowed(cfg, 1, "cust-2") == 1
    assert asyncio.run(rate_limiter.recent_request_counts(cfg)) == {"cust-1": 10, "cust-2": 1}


def test_admin_counts_include_every_process(tmp_path):
    path = tmp_path / "counts.db"
    other = rate_limiter.SharedCounts(str(path))
    other.take("cust-1", LIMIT, time.time())
    other.close()
    _allowed(_cfg(path), 2)
    assert asyncio.run(rate_limiter.recent_request_counts(_cfg(path))) == {"cust-1": 3}
    # Without a shared file the page shows this process
    assert asyncio.run(rate_limiter.recent_request_counts(_cfg(None))) == {"cust-1": 2}


def test_entrypoint_keeps_the_count_in_memory():
    """Buckets hold network addresses: never on the volume, never in a replica."""
    script = (project_root / "entrypoint.sh").read_text(encoding="utf-8")
    assert "RATE_LIMIT_SHARED_PATH=/dev/shm/" in script
    for name in ("fly.toml", "litestream.yml"):
        assert "RATE_LIMIT_SHARED_PATH" not in (project_root / name).read_text(encoding="utf-8")
