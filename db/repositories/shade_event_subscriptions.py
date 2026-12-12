"""Discord event subscriptions of the shades (PLAN §4.2 ter, P2-13): ``shade_event_subscriptions``.

Exposed as ``bot.db.event_subscriptions`` (built on first access, RAM budget).
Reads and writes only; every rule lives in ``shades/events.py``. Never read
per event: ``services/shades_events.py`` keeps an in-memory index built from
:meth:`list_active` at start and refreshed per server on every change.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger("moddy.database.shade_event_subscriptions")

_COLUMNS = ("id, guild_id, shade_id, event, filters, channel_id, note, chance, cooldown, "
            "aggregate, created_by, requested_by, status, paused_reason, last_fired_at, "
            "fire_count, last_outcome, created_at, updated_at")
_EDITABLE = {"filters", "channel_id", "note", "chance", "cooldown", "aggregate", "status",
             "paused_reason", "last_outcome"}


def _row(record) -> Dict[str, Any]:
    data = dict(record)
    if isinstance(data.get("filters"), str):
        data["filters"] = json.loads(data["filters"])
    data["filters"] = data.get("filters") or {}
    return data


class ShadeEventSubscriptionsRepository:
    """``bot.db.event_subscriptions``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    async def create(self, *, guild_id: int, shade_id: str, event: str, filters: dict,
                     channel_id: int, note: str, chance: int, cooldown: int, aggregate: bool,
                     created_by: int, requested_by: Optional[int]) -> Dict[str, Any]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                f"""INSERT INTO shade_event_subscriptions (guild_id, shade_id, event, filters,
                        channel_id, note, chance, cooldown, aggregate, created_by, requested_by)
                    VALUES ($1, $2, $3, $4::jsonb, $5, $6, $7, $8, $9, $10, $11)
                    RETURNING {_COLUMNS}""",
                guild_id, shade_id, event, json.dumps(filters or {}), channel_id, note, chance,
                cooldown, aggregate, created_by, requested_by)
        return _row(row)

    async def get(self, sub_id: int, guild_id: int) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT {_COLUMNS} FROM shade_event_subscriptions WHERE id = $1 AND guild_id = $2",
                sub_id, guild_id)
        return _row(row) if row else None

    async def list_guild(self, guild_id: int, statuses: Sequence[str] = ("active", "paused"),
                         limit: int = 50) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"""SELECT {_COLUMNS} FROM shade_event_subscriptions
                    WHERE guild_id = $1 AND status = ANY($2::text[])
                    ORDER BY id LIMIT $3""", guild_id, list(statuses), limit)
        return [_row(r) for r in rows]

    async def list_active(self, guild_ids: Sequence[int], limit: int = 5000) -> List[Dict[str, Any]]:
        """Every active subscription of these servers (the index, built once at start)."""
        if not guild_ids:
            return []
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"""SELECT {_COLUMNS} FROM shade_event_subscriptions
                    WHERE status = 'active' AND guild_id = ANY($1::bigint[])
                    ORDER BY id LIMIT $2""", [int(g) for g in guild_ids], limit)
        return [_row(r) for r in rows]

    async def count_active(self, guild_id: int) -> int:
        async with self._pool.acquire() as conn:
            return int(await conn.fetchval(
                "SELECT count(*) FROM shade_event_subscriptions WHERE guild_id = $1 "
                "AND status IN ('active', 'paused')", guild_id))

    async def update(self, sub_id: int, guild_id: int, **fields: Any) -> Optional[Dict[str, Any]]:
        unknown = set(fields) - _EDITABLE
        if unknown:
            raise ValueError(f"not editable: {sorted(unknown)}")
        if not fields:
            return await self.get(sub_id, guild_id)
        sets, args = [], [sub_id, guild_id]
        for name, value in fields.items():
            args.append(json.dumps(value or {}) if name == "filters" else value)
            cast = "::jsonb" if name == "filters" else ""
            sets.append(f"{name} = ${len(args)}{cast}")
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                f"""UPDATE shade_event_subscriptions SET {', '.join(sets)}, updated_at = now()
                    WHERE id = $1 AND guild_id = $2 RETURNING {_COLUMNS}""", *args)
        return _row(row) if row else None

    async def mark_fired(self, sub_id: int, guild_id: int, outcome: str) -> None:
        """One wake-up happened (written per fire, never per event)."""
        async with self._pool.acquire() as conn:
            await conn.execute(
                """UPDATE shade_event_subscriptions SET fire_count = fire_count + 1,
                       last_fired_at = now(), last_outcome = $3, updated_at = now()
                   WHERE id = $1 AND guild_id = $2""", sub_id, guild_id, outcome)
