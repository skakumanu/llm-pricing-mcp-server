"""Savings tracker: persist routing decisions and report per-org savings."""
import logging
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from src.services.model_names import names_same_model, strip_host

logger = logging.getLogger(__name__)

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS routing_savings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id TEXT,
    api_key_tier TEXT,
    requested_at REAL NOT NULL,
    recommended_model TEXT NOT NULL,
    recommended_provider TEXT NOT NULL,
    recommended_cost_per_1m REAL NOT NULL,
    baseline_model TEXT,
    baseline_cost_per_1m REAL,
    savings_per_1m REAL,
    task_type TEXT,
    routing_id TEXT,
    ide_context TEXT
)
"""

_CREATE_INDEX = """
CREATE INDEX IF NOT EXISTS idx_routing_savings_lookup
ON routing_savings (org_id, requested_at)
"""

_CREATE_FEEDBACK_TABLE = """
CREATE TABLE IF NOT EXISTS routing_feedback (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    routing_id TEXT NOT NULL,
    was_used INTEGER NOT NULL,
    actual_model_used TEXT,
    notes TEXT,
    feedback_at REAL NOT NULL
)
"""

_CREATE_FEEDBACK_INDEX = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_feedback_routing_id
ON routing_feedback (routing_id)
"""

_INSERT = """
INSERT INTO routing_savings
    (org_id, api_key_tier, requested_at,
     recommended_model, recommended_provider, recommended_cost_per_1m,
     baseline_model, baseline_cost_per_1m, savings_per_1m, task_type, routing_id, ide_context)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_INSERT_FEEDBACK = """
INSERT OR IGNORE INTO routing_feedback (routing_id, was_used, actual_model_used, notes, feedback_at)
VALUES (?, ?, ?, ?, ?)
"""

_QUERY = """
SELECT id, org_id, api_key_tier, requested_at,
       recommended_model, recommended_provider, recommended_cost_per_1m,
       baseline_model, baseline_cost_per_1m, savings_per_1m, task_type, ide_context
FROM routing_savings
WHERE requested_at >= ?
{where_extra}
ORDER BY requested_at DESC
LIMIT ?
"""

_IDE_BREAKDOWN_QUERY = """
SELECT
    ide_context,
    COUNT(*) AS total_decisions,
    COALESCE(SUM(savings_per_1m), 0.0) AS total_savings,
    COUNT(CASE WHEN rf.was_used = 1 THEN 1 END) * 1.0 / NULLIF(COUNT(rf.id), 0) AS acceptance_rate
FROM routing_savings rs
LEFT JOIN routing_feedback rf ON rs.routing_id = rf.routing_id
WHERE rs.requested_at >= ? {where_extra}
GROUP BY ide_context
ORDER BY total_decisions DESC
"""

_TOTAL_QUERY = """
SELECT COUNT(*) FROM routing_savings WHERE requested_at >= ? {where_extra}
"""

_SUM_SAVINGS_QUERY = """
SELECT COALESCE(SUM(savings_per_1m), 0.0), AVG(savings_per_1m) FROM routing_savings
WHERE requested_at >= ? {where_extra}
"""

_ACCEPTANCE_RATE_QUERY = """
SELECT
    COUNT(CASE WHEN rf.was_used = 1 THEN 1 END) * 1.0 / COUNT(rf.id)
FROM routing_savings rs
JOIN routing_feedback rf ON rs.routing_id = rf.routing_id
WHERE rs.requested_at >= ? {where_extra}
"""


def next_choice(model, others: Iterable) -> Dict[str, Any]:
    """The baseline that a pick's saving is measured against, as record_routing() arguments.

    It is the next model on the ranked list, which is what the caller would most likely
    have used instead (v1.121.0). The dearest alternative made every pick look like a
    large saving. The same model from another host is skipped, since that is no other
    choice of model. Empty when there is no other model, and then no saving is counted.
    """
    own = strip_host(model.model_name)
    for other in others:
        name = strip_host(other.model_name)
        if not (names_same_model(name, own) or names_same_model(own, name)):
            return {
                "baseline_model": other.model_name,
                "baseline_cost_per_1m": (other.cost_per_input_token + other.cost_per_output_token) / 2 * 1_000_000,
            }
    return {}


class SavingsTrackerService:
    """Records routing decisions to SQLite and exposes per-org savings queries."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path

    async def initialize(self) -> None:
        """Create tables and apply any pending schema migrations."""
        import aiosqlite
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(_CREATE_TABLE)
            await db.execute(_CREATE_INDEX)
            await db.execute(_CREATE_FEEDBACK_TABLE)
            await db.execute(_CREATE_FEEDBACK_INDEX)
            # Migrate: add routing_id column to routing_savings if missing
            import aiosqlite as _aiosqlite
            try:
                await db.execute("ALTER TABLE routing_savings ADD COLUMN routing_id TEXT")
            except _aiosqlite.OperationalError:
                pass  # nosec B110 — column already exists, this is intentional
            try:
                await db.execute("ALTER TABLE routing_savings ADD COLUMN ide_context TEXT")
            except _aiosqlite.OperationalError:
                pass  # nosec B110 — column already exists, this is intentional
            await db.commit()

    async def list_routing(self, org_id: str, limit: int = 100000) -> List[Dict[str, Any]]:
        """v1.87.0 account export: every routing decision of exactly one org."""
        import aiosqlite
        async with aiosqlite.connect(self._db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT id, org_id, api_key_tier, requested_at, recommended_model, recommended_provider, "
                "recommended_cost_per_1m, baseline_model, baseline_cost_per_1m, savings_per_1m, task_type, "
                "routing_id, ide_context FROM routing_savings WHERE org_id = ? ORDER BY requested_at, id LIMIT ?",
                (org_id, limit),
            ) as cur:
                rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def list_feedback(self, org_id: str, limit: int = 100000) -> List[Dict[str, Any]]:
        """v1.87.0 account export: feedback on the org's routing decisions (joined via routing_id,
        because routing_feedback itself carries no org_id)."""
        import aiosqlite
        async with aiosqlite.connect(self._db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT id, routing_id, was_used, actual_model_used, notes, feedback_at FROM routing_feedback "
                "WHERE routing_id IN (SELECT routing_id FROM routing_savings WHERE org_id = ?) "
                "ORDER BY feedback_at, id LIMIT ?",
                (org_id, limit),
            ) as cur:
                rows = await cur.fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["was_used"] = bool(d.get("was_used"))
            out.append(d)
        return out

    async def delete_org(self, org_id: str) -> int:
        """v1.87.0 account deletion: feedback first (it is found through the org's routing ids),
        then the routing decisions. Returns the number of routing rows removed."""
        import aiosqlite
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(
                "DELETE FROM routing_feedback "
                "WHERE routing_id IN (SELECT routing_id FROM routing_savings WHERE org_id = ?)",
                (org_id,),
            )
            cur = await db.execute("DELETE FROM routing_savings WHERE org_id = ?", (org_id,))
            await db.commit()
            return cur.rowcount or 0

    async def record_routing(
        self,
        recommended_model: str,
        recommended_provider: str,
        recommended_cost_per_1m: float,
        org_id: Optional[str] = None,
        api_key_tier: Optional[str] = None,
        baseline_model: Optional[str] = None,
        baseline_cost_per_1m: Optional[float] = None,
        task_type: Optional[str] = None,
        routing_id: Optional[str] = None,
        ide_context: Optional[str] = None,
    ) -> None:
        """Persist a routing decision."""
        import aiosqlite
        savings = None
        if baseline_cost_per_1m is not None:
            savings = max(0.0, baseline_cost_per_1m - recommended_cost_per_1m)

        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(_INSERT, (
                org_id,
                api_key_tier,
                time.time(),
                recommended_model,
                recommended_provider,
                recommended_cost_per_1m,
                baseline_model,
                baseline_cost_per_1m,
                savings,
                task_type,
                routing_id,
                ide_context,
            ))
            await db.commit()

    async def record_feedback(
        self,
        routing_id: str,
        was_used: bool,
        actual_model_used: Optional[str] = None,
        notes: Optional[str] = None,
    ) -> None:
        """Persist caller feedback for a prior routing decision."""
        import aiosqlite
        async with aiosqlite.connect(self._db_path) as db:
            await db.execute(_INSERT_FEEDBACK, (
                routing_id,
                1 if was_used else 0,
                actual_model_used,
                notes,
                time.time(),
            ))
            await db.commit()

    async def get_acceptance_rate(
        self,
        org_id: Optional[str] = None,
        days: int = 30,
    ) -> Optional[float]:
        """Return fraction of routing decisions where the recommendation was used, or None."""
        import aiosqlite
        cutoff = time.time() - days * 86400
        extra_clauses: List[str] = []
        params: List[Any] = [cutoff]
        if org_id:
            extra_clauses.append("AND rs.org_id = ?")
            params.append(org_id)
        where_extra = " ".join(extra_clauses)
        sql = _ACCEPTANCE_RATE_QUERY.format(where_extra=where_extra)
        async with aiosqlite.connect(self._db_path) as db:
            async with db.execute(sql, params) as cur:
                row = await cur.fetchone()
        if row is None or row[0] is None:
            return None
        return round(float(row[0]), 4)

    async def get_ide_breakdown(self, days: int = 30, org_id: Optional[str] = None) -> List[Dict[str, Any]]:
        """Return routing decision counts, savings, and acceptance rate grouped by ide_context."""
        import aiosqlite
        params: List[Any] = [time.time() - days * 86400]
        if org_id:
            params.append(org_id)
        sql = _IDE_BREAKDOWN_QUERY.format(where_extra="AND rs.org_id = ?" if org_id else "")
        async with aiosqlite.connect(self._db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(sql, params) as cur:
                rows = await cur.fetchall()
        return [
            {
                "ide_context": r["ide_context"],
                "total_decisions": r["total_decisions"],
                "total_savings_per_1m": round(float(r["total_savings"]), 4),
                "acceptance_rate": round(float(r["acceptance_rate"]), 4) if r["acceptance_rate"] is not None else None,
            }
            for r in rows
        ]

    async def get_savings(
        self,
        org_id: Optional[str] = None,
        days: int = 30,
        limit: int = 100,
    ) -> Dict[str, Any]:
        """Return routing records within the last `days` days, optionally filtered by org."""
        import aiosqlite
        cutoff = time.time() - days * 86400
        extra_clauses: List[str] = []
        params: List[Any] = [cutoff]

        if org_id:
            extra_clauses.append("AND org_id = ?")
            params.append(org_id)

        where_extra = " ".join(extra_clauses)
        query_sql = _QUERY.format(where_extra=where_extra)
        total_sql = _TOTAL_QUERY.format(where_extra=where_extra)
        sum_sql = _SUM_SAVINGS_QUERY.format(where_extra=where_extra)

        async with aiosqlite.connect(self._db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(total_sql, params) as cur:
                total = (await cur.fetchone())[0]
            async with db.execute(sum_sql, params) as cur:
                total_savings, avg_savings = await cur.fetchone()
            async with db.execute(query_sql, params + [limit]) as cur:
                rows = await cur.fetchall()

        records = [dict(r) for r in rows]

        acceptance_rate = await self.get_acceptance_rate(org_id=org_id, days=days)
        return {
            "records": records,
            "total": total,
            "total_savings_per_1m": total_savings,
            # What one million tokens saved on average; None when no pick had a baseline
            "avg_savings_per_1m": None if avg_savings is None else round(avg_savings, 6),
            "acceptance_rate": acceptance_rate,
        }


_savings_service: Optional[SavingsTrackerService] = None


def get_savings_tracker() -> SavingsTrackerService:
    """Return the singleton SavingsTrackerService (must call init first)."""
    if _savings_service is None:
        raise RuntimeError("SavingsTrackerService has not been initialized")
    return _savings_service


async def init_savings_tracker(db_path: str) -> SavingsTrackerService:
    """Create, initialize, and register the singleton service."""
    global _savings_service
    _savings_service = SavingsTrackerService(db_path)
    await _savings_service.initialize()
    return _savings_service
