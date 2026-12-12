"""Scheduled wake-ups of the shades (PLAN §4.2 bis, P2-12): ``shade_wakeups``.

Exposed as ``bot.db.wakeups`` (a namespace, like ``bot.db.shades``). Reads and
writes only; every rule lives in ``shades/wakeups.py``. The sweep claims due
rows with ``FOR UPDATE SKIP LOCKED`` and writes their next state in the same
transaction (:meth:`claim_due`): two processes never fire the same wake-up.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence

logger = logging.getLogger("moddy.database.shade_wakeups")

_COLUMNS = ("id, guild_id, channel_id, shade_id, created_by, requested_by, note, kind, "
            "next_fire_at, timezone, recurrence, last_fired_at, fire_count, status, "
            "paused_reason, last_outcome, conversation_id, created_at, updated_at")
_EDITABLE = {"channel_id", "note", "kind", "next_fire_at", "timezone", "recurrence", "status",
             "paused_reason", "last_outcome", "fire_count", "last_fired_at"}


def _row(record) -> Dict[str, Any]:
    data = dict(record)
    if isinstance(data.get("recurrence"), str):
        data["recurrence"] = json.loads(data["recurrence"])
    return data


class ShadeWakeupsRepository:
    """``bot.db.wakeups``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    async def create(self, *, guild_id: int, channel_id: int, shade_id: str, created_by: int,
                     requested_by: Optional[int], note: str, kind: str, next_fire_at: datetime,
                     timezone: str, recurrence: Optional[dict],
                     conversation_id: Optional[str] = None) -> Dict[str, Any]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                f"""INSERT INTO shade_wakeups (guild_id, channel_id, shade_id, created_by,
                        requested_by, note, kind, next_fire_at, timezone, recurrence,
                        conversation_id)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10::jsonb, $11)
                    RETURNING {_COLUMNS}""",
                guild_id, channel_id, shade_id, created_by, requested_by, note, kind,
                next_fire_at, timezone, json.dumps(recurrence) if recurrence else None,
                conversation_id)
        return _row(row)

    async def get(self, wakeup_id: int, guild_id: int) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT {_COLUMNS} FROM shade_wakeups WHERE id = $1 AND guild_id = $2",
                wakeup_id, guild_id)
        return _row(row) if row else None

    async def list_guild(self, guild_id: int, statuses: Sequence[str] = ("active", "paused"),
                         limit: int = 50) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"""SELECT {_COLUMNS} FROM shade_wakeups
                    WHERE guild_id = $1 AND status = ANY($2::text[])
                    ORDER BY next_fire_at LIMIT $3""", guild_id, list(statuses), limit)
        return [_row(r) for r in rows]

    async def count_active(self, guild_id: int, channel_id: Optional[int] = None) -> int:
        async with self._pool.acquire() as conn:
            if channel_id is None:
                return int(await conn.fetchval(
                    "SELECT count(*) FROM shade_wakeups WHERE guild_id = $1 "
                    "AND status IN ('active', 'paused')", guild_id))
            return int(await conn.fetchval(
                "SELECT count(*) FROM shade_wakeups WHERE guild_id = $1 AND channel_id = $2 "
                "AND status IN ('active', 'paused')", guild_id, channel_id))

    async def update(self, wakeup_id: int, guild_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
        unknown = set(fields) - _EDITABLE
        if unknown:
            raise ValueError(f"not editable: {sorted(unknown)}")
        if not fields:
            return await self.get(wakeup_id, guild_id)
        sets, args = [], [wakeup_id, guild_id]
        for name, value in fields.items():
            args.append(json.dumps(value) if name == "recurrence" and value is not None
                        else value)
            cast = "::jsonb" if name == "recurrence" else ""
            sets.append(f"{name} = ${len(args)}{cast}")
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                f"""UPDATE shade_wakeups SET {', '.join(sets)}, updated_at = now()
                    WHERE id = $1 AND guild_id = $2 RETURNING {_COLUMNS}""", *args)
        return _row(row) if row else None

    async def claim_due(self, now: datetime, limit: int,
                        plan: Callable[[Dict[str, Any], datetime], Any]) -> List[tuple]:
        """Due active rows, each with its :class:`shades.wakeups.FirePlan`, the new
        state written before returning (at most once, even with several processes)."""
        out: List[tuple] = []
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                rows = await conn.fetch(
                    f"""SELECT {_COLUMNS} FROM shade_wakeups
                        WHERE status = 'active' AND next_fire_at <= $1
                        ORDER BY next_fire_at LIMIT $2
                        FOR UPDATE SKIP LOCKED""", now, limit)
                for record in rows:
                    row = _row(record)
                    fp = plan(row, now)
                    await conn.execute(
                        """UPDATE shade_wakeups SET status = $2, next_fire_at = $3,
                               fire_count = $4, last_outcome = $5,
                               last_fired_at = CASE WHEN $6 THEN $7 ELSE last_fired_at END,
                               updated_at = now()
                           WHERE id = $1""",
                        row["id"], fp.status, fp.next_fire_at, fp.fire_count, fp.outcome,
                        fp.fire, now)
                    out.append((row, fp))
        return out

    async def pause_guild(self, guild_id: int, reason: str) -> int:
        async with self._pool.acquire() as conn:
            result = await conn.execute(
                """UPDATE shade_wakeups SET status = 'paused', paused_reason = $2,
                       updated_at = now()
                   WHERE guild_id = $1 AND status = 'active'""", guild_id, reason)
        return int(str(result).rsplit(" ", 1)[-1] or 0)
