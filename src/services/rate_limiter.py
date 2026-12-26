"""Per-key sliding-window rate limiter (moved out of src/main.py in v1.80.0).

The security middleware (per-IP / per-key buckets), the dispatch branch of
POST /v1/chat/completions and the MCP ``dispatch`` tool all consume from the same count,
so a customer's dispatch bucket (keyed by customer id) is shared across transports.

With ``rate_limit_shared_path`` set (entrypoint.sh does that, next to ``--workers``) the
worker processes keep one count in a small SQLite file. The file belongs on a memory-backed
path such as /dev/shm: buckets hold network addresses, which must not reach the disk or a
backup, and a count is worthless after a restart. Without the setting, or while the file
cannot be used, each process counts for itself; a caller is never refused because of a fault.

src/main.py re-imports ``_rate_limit_store``, ``_rate_limit_lock`` and
``cleanup_stale_rate_limit_entries`` as the same objects. This module deliberately
imports nothing from ``src.main`` and takes the settings object explicitly, so the
caller decides which settings instance governs the tier limits.
"""
import asyncio
import logging
import sqlite3
import time
from collections import defaultdict, deque
from typing import Any, Callable, Deque, Dict, Optional, TypeVar

from src.services.tiers import rate_limit_for

logger = logging.getLogger(__name__)

_rate_limit_store: Dict[str, Deque[float]] = defaultdict(deque)
_rate_limit_lock = asyncio.Lock()
_last_rate_limit_cleanup = time.time()

WINDOW_S = 60.0
_BUSY_TIMEOUT_S = 0.25  # longest a request waits for the other process; a count takes far less
_RETRY_AFTER_S = 5.0    # after a fault, how long this process counts alone before trying again

T = TypeVar("T")


class SharedCounts:
    """One request count for all worker processes on this machine.

    Calls are synchronous on purpose: they take microseconds, less than a thread hop would.
    Every method returns None when the file cannot be used.
    """

    def __init__(self, path: str) -> None:
        self.path = path
        self._db: Optional[sqlite3.Connection] = None
        self._retry_at = 0.0
        self._purged_at = 0.0

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=_BUSY_TIMEOUT_S, isolation_level=None, check_same_thread=False)
        try:
            # Not WAL: switching to it can fail when two workers start together.
            db.execute("PRAGMA journal_mode=TRUNCATE")
            db.execute("PRAGMA synchronous=OFF")
            db.execute("CREATE TABLE IF NOT EXISTS hits (bucket TEXT NOT NULL, at REAL NOT NULL)")
            db.execute("CREATE INDEX IF NOT EXISTS hits_bucket_at ON hits (bucket, at)")
        except sqlite3.Error:
            db.close()
            raise
        return db

    def _use(self, work: Callable[[sqlite3.Connection], T]) -> Optional[T]:
        if time.monotonic() < self._retry_at:
            return None
        try:
            if self._db is None:
                self._db = self._open()
            return work(self._db)
        except sqlite3.Error as exc:
            logger.warning("Shared request count not usable (%s); counting in this process for %.0f s",
                           exc, _RETRY_AFTER_S)
            self.close()
            self._retry_at = time.monotonic() + _RETRY_AFTER_S
            return None

    def close(self) -> None:
        if self._db is not None:
            self._db.close()
            self._db = None

    def take(self, bucket_key: str, limit: int, now: float) -> Optional[bool]:
        """Count one request; False when the last minute already holds ``limit``."""
        def work(db: sqlite3.Connection) -> bool:
            if now - self._purged_at >= WINDOW_S:
                db.execute("DELETE FROM hits WHERE at < ?", (now - WINDOW_S,))
                self._purged_at = now
            # One statement, so no other process can count between the check and the insert
            return db.execute(
                "INSERT INTO hits (bucket, at) SELECT ?1, ?2 "
                "WHERE (SELECT COUNT(*) FROM hits WHERE bucket = ?1 AND at >= ?3) < ?4",
                (bucket_key, now, now - WINDOW_S, limit)).rowcount == 1
        return self._use(work)

    def recent(self, now: float) -> Optional[Dict[str, int]]:
        return self._use(lambda db: dict(db.execute(
            "SELECT bucket, COUNT(*) FROM hits WHERE at > ? GROUP BY bucket", (now - WINDOW_S,)).fetchall()))


_shared: Optional[SharedCounts] = None


def _shared_counts(cfg: Any) -> Optional[SharedCounts]:
    global _shared
    path = getattr(cfg, "rate_limit_shared_path", None)
    if not path:
        return None
    if _shared is None or _shared.path != path:
        if _shared is not None:
            _shared.close()
        _shared = SharedCounts(path)
    return _shared


async def cleanup_stale_rate_limit_entries():
    """Periodically remove IP entries with no recent requests to prevent memory leak."""
    global _last_rate_limit_cleanup
    now = time.time()
    if now - _last_rate_limit_cleanup > 3600:  # Cleanup every hour
        async with _rate_limit_lock:
            stale_threshold = now - 3600
            to_remove = [
                ip for ip, bucket in _rate_limit_store.items()
                if not bucket or bucket[-1] < stale_threshold
            ]
            for ip in to_remove:
                del _rate_limit_store[ip]
            if to_remove:
                logger.debug("Rate limit cleanup: removed %d stale IP entries", len(to_remove))
        _last_rate_limit_cleanup = now


async def rate_limit_allow(bucket_key: str, tier: str, cfg: Any) -> bool:
    """Consume one request from `bucket_key`'s per-minute token bucket; False when exhausted.

    The one limiter implementation: the security middleware calls it for every
    non-bypassed path, and both dispatch entry points (the HTTP dispatch branch of
    /v1/chat/completions and the MCP ``dispatch`` tool) call it directly with the
    authenticated customer's id and tier. Same store, same lock. ``cfg`` supplies the
    tier limits (rate_limit_free / _pro / _enterprise / _per_minute).
    """
    tier_limit = rate_limit_for(tier, cfg)  # the one tier -> req/min map (src/services/tiers.py)
    now = time.time()
    window_start = now - WINDOW_S
    async with _rate_limit_lock:
        bucket = _rate_limit_store[bucket_key]
        while bucket and bucket[0] < window_start:
            bucket.popleft()
        shared = _shared_counts(cfg)
        allowed = shared.take(bucket_key, tier_limit, now) if shared else None
        if allowed is None:
            allowed = len(bucket) < tier_limit
        if allowed:
            bucket.append(now)  # also with a shared count, so this process can go on alone
    return allowed


async def recent_request_counts(cfg: Any) -> Dict[str, int]:
    """Requests in the last minute per bucket, for the admin page."""
    now = time.time()
    async with _rate_limit_lock:
        shared = _shared_counts(cfg)
        counts = shared.recent(now) if shared else None
        if counts is None:
            counts = {key: sum(1 for t in bucket if now - t < WINDOW_S) for key, bucket in _rate_limit_store.items()}
    return {key: n for key, n in counts.items() if n}
