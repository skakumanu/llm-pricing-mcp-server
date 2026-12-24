"""Usage tracker: persist caller-reported LLM usage events and report actual spend.

Unlike pricing_history.py (which snapshots catalogue prices) or savings_tracker.py
(which records routing recommendations), this records what a caller says they actually
spent — the "actual" counterpart to estimate_cost's hypothetical numbers. Cost is always
computed server-side from current pricing at ingestion time, never trusted from the
caller, so a usage event's cost reflects this server's pricing data, not a self-reported
figure.
"""
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiosqlite

from src.services.task_costs import EFFORT_LEVELS

logger = logging.getLogger(__name__)


@asynccontextmanager
async def _open_db(db_path: str):
    """Open an aiosqlite connection with WAL mode and busy timeout pre-configured."""
    async with aiosqlite.connect(db_path) as db:
        await db.execute("PRAGMA journal_mode=WAL")
        await db.execute("PRAGMA busy_timeout=5000")
        yield db


_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS usage_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    org_id TEXT,
    recorded_at REAL NOT NULL,
    occurred_at REAL NOT NULL,
    provider TEXT NOT NULL,
    model_name TEXT NOT NULL,
    input_tokens INTEGER NOT NULL,
    output_tokens INTEGER NOT NULL,
    cost_usd REAL NOT NULL,
    request_id TEXT,
    session_id TEXT
)
"""

_CREATE_INDEX = """
CREATE INDEX IF NOT EXISTS idx_usage_events_lookup
ON usage_events (org_id, occurred_at)
"""

_CREATE_SESSION_INDEX = """
CREATE INDEX IF NOT EXISTS idx_usage_events_session
ON usage_events (session_id, occurred_at)
"""

# request_id is optional (NULL allowed), but when supplied it must be unique per org so
# a duplicate submission (e.g. a retried client call) is a no-op, not a double-count.
# SQLite treats each NULL as distinct under a UNIQUE constraint, so rows without a
# request_id never collide with each other.
_CREATE_DEDUPE_INDEX = """
CREATE UNIQUE INDEX IF NOT EXISTS idx_usage_events_dedupe
ON usage_events (org_id, request_id)
"""

_INSERT = """
INSERT OR IGNORE INTO usage_events
    (org_id, recorded_at, occurred_at, provider, model_name, input_tokens, output_tokens,
     cost_usd, request_id, session_id, is_estimated, cached_input_tokens, effort, task_finished)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
"""

_SUMMARY_TOTALS_QUERY = """
SELECT
    COUNT(*) AS total_requests,
    COALESCE(SUM(cost_usd), 0.0) AS total_cost_usd,
    COALESCE(SUM(input_tokens), 0) AS total_input_tokens,
    COALESCE(SUM(output_tokens), 0) AS total_output_tokens,
    COALESCE(SUM(CASE WHEN is_estimated = 1 THEN 1 ELSE 0 END), 0) AS estimated_request_count
FROM usage_events
WHERE occurred_at >= ?
{where_extra}
"""

_SUMMARY_BY_MODEL_QUERY = """
SELECT
    model_name,
    provider,
    COUNT(*) AS request_count,
    COALESCE(SUM(cost_usd), 0.0) AS total_cost_usd
FROM usage_events
WHERE occurred_at >= ?
{where_extra}
GROUP BY model_name, provider
ORDER BY total_cost_usd DESC
"""

_SUMMARY_BY_PROVIDER_QUERY = """
SELECT
    provider,
    COUNT(*) AS request_count,
    COALESCE(SUM(cost_usd), 0.0) AS total_cost_usd
FROM usage_events
WHERE occurred_at >= ?
{where_extra}
GROUP BY provider
ORDER BY total_cost_usd DESC
"""

_SESSION_TOTALS_QUERY = """
SELECT
    COUNT(*) AS total_requests,
    COALESCE(SUM(cost_usd), 0.0) AS total_cost_usd,
    COALESCE(SUM(input_tokens), 0) AS total_input_tokens,
    COALESCE(SUM(output_tokens), 0) AS total_output_tokens,
    COALESCE(SUM(CASE WHEN is_estimated = 1 THEN 1 ELSE 0 END), 0) AS estimated_request_count,
    MIN(occurred_at) AS first_occurred_at,
    MAX(occurred_at) AS last_occurred_at
FROM usage_events
WHERE session_id = ?
{where_extra}
"""

_SESSION_BY_MODEL_QUERY = """
SELECT
    model_name,
    provider,
    COUNT(*) AS request_count,
    COALESCE(SUM(input_tokens), 0) AS input_tokens,
    COALESCE(SUM(output_tokens), 0) AS output_tokens,
    COALESCE(SUM(cost_usd), 0.0) AS cost_usd,
    COALESCE(SUM(CASE WHEN is_estimated = 1 THEN 1 ELSE 0 END), 0) AS estimated_request_count
FROM usage_events
WHERE session_id = ?
{where_extra}
GROUP BY model_name, provider
ORDER BY cost_usd DESC
"""

# v1.99.0: one task is one session_id. A session counts when it was active in the window, and then
# with everything it ever cost, so a task that started before the window is not reported too cheap.
_TASK_SPEND_QUERY = """
SELECT org_id, session_id, model_name, effort,
       SUM(cost_usd) AS cost_usd, MAX(is_estimated) AS is_estimated
FROM usage_events
WHERE session_id IN (SELECT session_id FROM usage_events WHERE occurred_at >= ? {where_extra})
AND input_tokens + output_tokens > 0
{where_extra}
GROUP BY org_id, session_id, model_name, effort
"""

_TASK_MARKS_QUERY = """
SELECT org_id, session_id, task_finished
FROM usage_events
WHERE session_id IN (SELECT session_id FROM usage_events WHERE occurred_at >= ? {where_extra})
AND task_finished IS NOT NULL
{where_extra}
ORDER BY id
"""

_ADDED_COLUMNS = (
    "cached_input_tokens INTEGER NOT NULL DEFAULT 0",
    "effort TEXT",
    "task_finished INTEGER",   # NULL: nobody said whether the task finished
)


def usage_marks_error(
    input_tokens: Optional[int], cached_input_tokens: Any = 0, effort: Any = None,
    task_finished: Any = None, session_id: Any = None,
) -> Optional[str]:
    """Why these optional fields of a usage event can't be recorded, or None when they can."""
    if isinstance(cached_input_tokens, bool) or not isinstance(cached_input_tokens, int) or cached_input_tokens < 0:
        return "cached_input_tokens must be a non-negative integer"
    if input_tokens is not None and cached_input_tokens > input_tokens:
        return "cached_input_tokens is part of input_tokens, so it can't be larger"
    if effort is not None and effort not in EFFORT_LEVELS:
        return f"Unknown effort. Valid options: {list(EFFORT_LEVELS)}"
    if task_finished is not None and not isinstance(task_finished, bool):
        return "task_finished must be true or false"
    if task_finished is not None and not session_id:
        return "task_finished needs a session_id, which says which calls belong to the task"
    return None


def summarize_tasks(spend: List[Dict[str, Any]], marks: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Cost per finished task, by the models and effort level the task used.

    Failed attempts cost money too, so their spend counts towards the tasks that did finish. Tasks
    nobody marked are only counted: guessing that they finished would make every model look cheaper.
    """
    finished = {(m["org_id"], m["session_id"]): bool(m["task_finished"]) for m in marks}   # the last mark wins
    tasks: Dict[Any, Dict[str, Any]] = {}
    for row in spend:
        task = tasks.setdefault((row["org_id"], row["session_id"]),
                                {"models": set(), "efforts": set(), "cost": 0.0, "estimated": False})
        task["models"].add(row["model_name"])
        if row["effort"]:
            task["efforts"].add(row["effort"])
        task["cost"] += row["cost_usd"]
        task["estimated"] = task["estimated"] or bool(row["is_estimated"])

    groups: Dict[Any, Dict[str, Any]] = {}
    for key, task in tasks.items():
        if key not in finished:
            continue
        efforts = task["efforts"]
        effort = "mixed" if len(efforts) > 1 else next(iter(efforts), None)
        models = tuple(sorted(task["models"]))
        group = groups.setdefault((models, effort), {
            "models": list(models), "effort": effort, "finished_tasks": 0, "unfinished_tasks": 0,
            "total_cost_usd": 0.0, "has_estimated_usage": False,
        })
        group["finished_tasks" if finished[key] else "unfinished_tasks"] += 1
        group["total_cost_usd"] += task["cost"]
        group["has_estimated_usage"] = group["has_estimated_usage"] or task["estimated"]

    rows = []
    for group in groups.values():
        done, total = group["finished_tasks"], group["total_cost_usd"]
        rows.append({**group, "total_cost_usd": round(total, 6),
                     "cost_per_finished_task_usd": round(total / done, 6) if done else None})
    rows.sort(key=lambda r: (r["cost_per_finished_task_usd"] is None, r["cost_per_finished_task_usd"] or 0.0))
    return {
        "finished": sum(r["finished_tasks"] for r in rows),
        "unfinished": sum(r["unfinished_tasks"] for r in rows),
        "not_marked": sum(1 for key in tasks if key not in finished),
        "by_model": rows,
    }


class UsageTrackerService:
    """Records caller-reported usage events to SQLite and reports per-org spend."""

    def __init__(self, db_path: str) -> None:
        self._db_path = db_path

    async def initialize(self) -> None:
        """Create the usage_events table and indexes if they don't exist."""
        Path(self._db_path).parent.mkdir(parents=True, exist_ok=True)
        async with _open_db(self._db_path) as db:
            await db.execute(_CREATE_TABLE)
            await db.execute(_CREATE_INDEX)
            await db.execute(_CREATE_DEDUPE_INDEX)
            # Migrate: add session_id column to usage_events if missing (pre-existing DBs
            # created before session-scoped analysis was added).
            try:
                await db.execute("ALTER TABLE usage_events ADD COLUMN session_id TEXT")
            except aiosqlite.OperationalError:
                pass  # nosec B110 — column already exists, this is intentional
            await db.execute(_CREATE_SESSION_INDEX)
            # Migrate: add is_estimated column to usage_events if missing (pre-existing DBs
            # created before bulk/estimated-usage import was added). Existing/live rows
            # default to 0 (exact) — they were always real token counts.
            try:
                await db.execute(
                    "ALTER TABLE usage_events ADD COLUMN is_estimated INTEGER NOT NULL DEFAULT 0"
                )
            except aiosqlite.OperationalError:
                pass  # nosec B110 — column already exists, this is intentional
            for column in _ADDED_COLUMNS:
                try:
                    await db.execute(f"ALTER TABLE usage_events ADD COLUMN {column}")
                except aiosqlite.OperationalError:
                    pass  # nosec B110 — column already exists, this is intentional
            await db.commit()

    async def list_events(self, org_id: str, limit: int = 100000) -> List[Dict[str, Any]]:
        """v1.87.0 account export: every usage event of exactly one org, oldest first."""
        async with _open_db(self._db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(
                "SELECT id, org_id, recorded_at, occurred_at, provider, model_name, input_tokens, "
                "output_tokens, cost_usd, request_id, session_id, is_estimated, cached_input_tokens, "
                "effort, task_finished "
                "FROM usage_events WHERE org_id = ? ORDER BY occurred_at, id LIMIT ?",
                (org_id, limit),
            ) as cur:
                rows = await cur.fetchall()
        return [dict(r) for r in rows]

    async def delete_org(self, org_id: str) -> int:
        """v1.87.0 account deletion: erase every usage event of one org."""
        async with _open_db(self._db_path) as db:
            cur = await db.execute("DELETE FROM usage_events WHERE org_id = ?", (org_id,))
            await db.commit()
            return cur.rowcount or 0

    async def record_event(
        self,
        provider: str,
        model_name: str,
        input_tokens: int,
        output_tokens: int,
        cost_usd: float,
        org_id: Optional[str] = None,
        occurred_at: Optional[float] = None,
        request_id: Optional[str] = None,
        session_id: Optional[str] = None,
        is_estimated: bool = False,
        cached_input_tokens: int = 0,
        effort: Optional[str] = None,
        task_finished: Optional[bool] = None,
    ) -> Dict[str, Any]:
        """Persist a usage event. Returns whether it was recorded or ignored as a duplicate.

        `is_estimated` defaults to False so every existing caller (record_usage, POST
        /usage, POST /usage/batch) keeps recording exact events exactly as before —
        only import_session_usage passes True, and only for entries it derived from
        raw text rather than a real token count.
        """
        occurred = occurred_at if occurred_at is not None else time.time()
        async with _open_db(self._db_path) as db:
            cursor = await db.execute(_INSERT, (
                org_id,
                time.time(),
                occurred,
                provider,
                model_name,
                input_tokens,
                output_tokens,
                cost_usd,
                request_id,
                session_id,
                1 if is_estimated else 0,
                cached_input_tokens,
                effort,
                None if task_finished is None else int(task_finished),
            ))
            await db.commit()
            duplicate = cursor.rowcount == 0 and request_id is not None
        return {"duplicate": duplicate}

    async def get_summary(
        self,
        org_id: Optional[str] = None,
        days: int = 30,
    ) -> Dict[str, Any]:
        """Return total spend and per-model/per-provider breakdowns within the last `days` days."""
        cutoff = time.time() - days * 86400
        extra_clauses: List[str] = []
        params: List[Any] = [cutoff]
        if org_id:
            extra_clauses.append("AND org_id = ?")
            params.append(org_id)
        where_extra = " ".join(extra_clauses)

        async with _open_db(self._db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(_SUMMARY_TOTALS_QUERY.format(where_extra=where_extra), params) as cur:
                totals = dict(await cur.fetchone())
            async with db.execute(_SUMMARY_BY_MODEL_QUERY.format(where_extra=where_extra), params) as cur:
                by_model = [dict(r) for r in await cur.fetchall()]
            async with db.execute(_SUMMARY_BY_PROVIDER_QUERY.format(where_extra=where_extra), params) as cur:
                by_provider = [dict(r) for r in await cur.fetchall()]
            task_params = params + params[1:]   # the org filter appears twice
            async with db.execute(_TASK_SPEND_QUERY.format(where_extra=where_extra), task_params) as cur:
                spend = [dict(r) for r in await cur.fetchall()]
            async with db.execute(_TASK_MARKS_QUERY.format(where_extra=where_extra), task_params) as cur:
                marks = [dict(r) for r in await cur.fetchall()]

        estimated_request_count = totals["estimated_request_count"]
        return {
            "org_id": org_id,
            "days": days,
            "total_requests": totals["total_requests"],
            "total_cost_usd": round(totals["total_cost_usd"], 6),
            "total_input_tokens": totals["total_input_tokens"],
            "total_output_tokens": totals["total_output_tokens"],
            "estimated_request_count": estimated_request_count,
            "has_estimated_usage": estimated_request_count > 0,
            "by_model": [
                {**row, "total_cost_usd": round(row["total_cost_usd"], 6)}
                for row in by_model
            ],
            "by_provider": [
                {**row, "total_cost_usd": round(row["total_cost_usd"], 6)}
                for row in by_provider
            ],
            "tasks": summarize_tasks(spend, marks),
        }

    async def get_session_usage(
        self,
        session_id: str,
        org_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Return actual usage totals + per-model breakdown for one session_id.

        `total_requests == 0` means no usage has ever been recorded for this
        session_id — callers should treat that as "no data", not an empty result.

        `org_id`, when supplied, additionally restricts results to rows recorded under
        that org — the same optional per-org scoping get_summary() already supports.
        session_id values are caller-generated and not guaranteed unguessable, so
        callers that know their own org_id (e.g. an authenticated customer) should pass
        it to avoid reading back another org's session by a guessed/leaked session_id.
        """
        where_extra = ""
        params: List[Any] = [session_id]
        if org_id:
            where_extra = "AND org_id = ?"
            params.append(org_id)

        async with _open_db(self._db_path) as db:
            db.row_factory = aiosqlite.Row
            async with db.execute(_SESSION_TOTALS_QUERY.format(where_extra=where_extra), params) as cur:
                totals = dict(await cur.fetchone())
            async with db.execute(_SESSION_BY_MODEL_QUERY.format(where_extra=where_extra), params) as cur:
                by_model = [dict(r) for r in await cur.fetchall()]

        estimated_request_count = totals["estimated_request_count"]
        return {
            "session_id": session_id,
            "total_requests": totals["total_requests"],
            "total_cost_usd": round(totals["total_cost_usd"], 6),
            "total_input_tokens": totals["total_input_tokens"],
            "total_output_tokens": totals["total_output_tokens"],
            "estimated_request_count": estimated_request_count,
            "has_estimated_usage": estimated_request_count > 0,
            "first_occurred_at": totals["first_occurred_at"],
            "last_occurred_at": totals["last_occurred_at"],
            "by_model": [
                {**row, "cost_usd": round(row["cost_usd"], 6)}
                for row in by_model
            ],
        }


_usage_tracker: Optional[UsageTrackerService] = None


def get_usage_tracker() -> UsageTrackerService:
    """Return the singleton UsageTrackerService (must call init first)."""
    if _usage_tracker is None:
        raise RuntimeError("UsageTrackerService has not been initialized")
    return _usage_tracker


async def init_usage_tracker(db_path: str) -> UsageTrackerService:
    """Create, initialize, and register the singleton service."""
    global _usage_tracker
    _usage_tracker = UsageTrackerService(db_path)
    await _usage_tracker.initialize()
    return _usage_tracker
