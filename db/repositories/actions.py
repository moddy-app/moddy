"""``action_runs``: one row per action run, refusals included (PLAN §7.5, P1-08).

Exposed as ``bot.db.actions`` (a namespace, like ``bot.db.shades``). Written
in the background by ``actions/runner.py``; read by the dashboard
(docs/integration/SHADES_INTEGRATION.md). Every query is parameterised.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger("moddy.database.actions")

RUN_STATUSES = ("ok", "refused", "failed", "simulated")
SURFACES = ("slash", "button", "shade", "dashboard", "system")


def _json(value: Any) -> Optional[str]:
    return None if value is None else json.dumps(value, ensure_ascii=False, default=str)


class ActionsRepository:
    """``bot.db.actions``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    async def insert_run(self, *, action_id: str, surface: str, status: str,
                         guild_id: Optional[int] = None, channel_id: Optional[int] = None,
                         actor_id: Optional[int] = None, via_shade: Optional[str] = None,
                         turn_id: Optional[str] = None, risk: Optional[int] = None,
                         params: Any = None, refusal_reason: Optional[str] = None,
                         result: Any = None, undo_of: Optional[int] = None) -> int:
        if status not in RUN_STATUSES:
            raise ValueError(f"unknown action run status {status!r}")
        if surface not in SURFACES:
            raise ValueError(f"unknown action surface {surface!r}")
        async with self._pool.acquire() as conn:
            return await conn.fetchval("""
                INSERT INTO action_runs (action_id, guild_id, channel_id, actor_id, surface,
                                         via_shade, turn_id, risk, params, status,
                                         refusal_reason, result, undo_of)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10, $11, $12::jsonb, $13)
                RETURNING id
            """, action_id, guild_id, channel_id, actor_id, surface, via_shade, turn_id, risk,
                _json(params or {}), status, refusal_reason, _json(result), undo_of)

    async def recent_runs(self, guild_id: int, *, limit: int = 50) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT * FROM action_runs WHERE guild_id = $1
                ORDER BY created_at DESC LIMIT $2
            """, guild_id, limit)
        return [dict(r) for r in rows]

    async def runs_of_turn(self, turn_id: str) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT * FROM action_runs WHERE turn_id = $1 ORDER BY id
            """, turn_id)
        return [dict(r) for r in rows]
