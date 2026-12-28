"""Giveaways (``giveaways``, ``giveaway_entries``, ``giveaway_messages``), as
``bot.db.giveaways``. See docs/features/GIVEAWAYS.md.

A giveaway goes ``running`` <-> ``paused`` -> ``drawing`` -> ``ended``. The draw
is claimed (``drawing``) before anything happens, and the end is announced once
(``announced``), so a restart in the middle loses neither.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple


def _row(row) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    found = dict(row)
    if isinstance(found.get("conditions"), str):
        found["conditions"] = json.loads(found["conditions"])
    return found


class GiveawayRepository:
    """``bot.db.giveaways``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    # -- one giveaway ---------------------------------------------------- #

    async def create(self, *, guild_id: int, channel_id: int, host_id: int, prize: str,
                     winners_count: int, conditions: Dict[str, Any],
                     ends_at: datetime) -> Dict[str, Any]:
        return _row(await self._pool.fetchrow("""
            INSERT INTO giveaways (guild_id, channel_id, host_id, prize, winners_count,
                                   conditions, ends_at)
            VALUES ($1, $2, $3, $4, $5, $6::jsonb, $7) RETURNING *
        """, guild_id, channel_id, host_id, prize, winners_count,
            json.dumps(conditions), ends_at))

    async def set_message(self, giveaway_id: int, message_id: int) -> None:
        await self._pool.execute("UPDATE giveaways SET message_id = $2 WHERE id = $1",
                                 giveaway_id, message_id)

    async def get(self, giveaway_id: int) -> Optional[Dict[str, Any]]:
        return _row(await self._pool.fetchrow(
            "SELECT * FROM giveaways WHERE id = $1", giveaway_id))

    async def delete(self, giveaway_id: int) -> None:
        await self._pool.execute("DELETE FROM giveaways WHERE id = $1", giveaway_id)

    # -- lists ------------------------------------------------------------ #

    async def running(self, guild_id: int) -> List[Dict[str, Any]]:
        rows = await self._pool.fetch("""
            SELECT g.*, (SELECT COUNT(*) FROM giveaway_entries e
                         WHERE e.giveaway_id = g.id) AS entries
            FROM giveaways g WHERE g.guild_id = $1 AND g.status IN ('running', 'paused')
            ORDER BY g.ends_at
        """, guild_id)
        return [_row(r) for r in rows]

    async def recent_ended(self, guild_id: int, limit: int = 25) -> List[Dict[str, Any]]:
        rows = await self._pool.fetch(
            "SELECT * FROM giveaways WHERE guild_id = $1 AND status = 'ended' "
            "ORDER BY ended_at DESC LIMIT $2", guild_id, limit)
        return [_row(r) for r in rows]

    # -- entries ----------------------------------------------------------- #

    async def has_entry(self, giveaway_id: int, user_id: int) -> bool:
        return await self._pool.fetchval(
            "SELECT TRUE FROM giveaway_entries WHERE giveaway_id = $1 AND user_id = $2",
            giveaway_id, user_id) is not None

    async def add_entry(self, giveaway_id: int, user_id: int,
                        max_entries: Optional[int]) -> bool:
        """False when the giveaway is full. The row lock keeps the last place
        from being given twice."""
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SELECT 1 FROM giveaways WHERE id = $1 FOR UPDATE",
                                   giveaway_id)
                if max_entries and await conn.fetchval(
                        "SELECT COUNT(*) FROM giveaway_entries WHERE giveaway_id = $1",
                        giveaway_id) >= max_entries:
                    return False
                await conn.execute(
                    "INSERT INTO giveaway_entries (giveaway_id, user_id) VALUES ($1, $2) "
                    "ON CONFLICT DO NOTHING", giveaway_id, user_id)
        return True

    async def remove_entry(self, giveaway_id: int, user_id: int) -> None:
        await self._pool.execute(
            "DELETE FROM giveaway_entries WHERE giveaway_id = $1 AND user_id = $2",
            giveaway_id, user_id)

    async def entries(self, giveaway_id: int) -> List[int]:
        rows = await self._pool.fetch(
            "SELECT user_id FROM giveaway_entries WHERE giveaway_id = $1", giveaway_id)
        return [r["user_id"] for r in rows]

    async def entry_count(self, giveaway_id: int) -> int:
        return await self._pool.fetchval(
            "SELECT COUNT(*) FROM giveaway_entries WHERE giveaway_id = $1", giveaway_id)

    # -- messages sent since the start ------------------------------------- #

    async def counting_messages(self) -> List[Tuple[int, int]]:
        """``(guild_id, giveaway_id)`` of every giveaway asking for messages."""
        rows = await self._pool.fetch(
            "SELECT guild_id, id FROM giveaways "
            "WHERE status IN ('running', 'paused') AND conditions ? 'messages'")
        return [(r["guild_id"], r["id"]) for r in rows]

    async def add_messages(self, counts: Iterable[Tuple[int, int, int]]) -> None:
        """``(giveaway_id, user_id, how many)``. A giveaway gone meanwhile is skipped."""
        await self._pool.executemany("""
            INSERT INTO giveaway_messages (giveaway_id, user_id, count)
            SELECT $1, $2, $3 WHERE EXISTS (SELECT 1 FROM giveaways WHERE id = $1)
            ON CONFLICT (giveaway_id, user_id) DO UPDATE SET
                count = giveaway_messages.count + EXCLUDED.count
        """, list(counts))

    async def message_counts(self, giveaway_id: int) -> Dict[int, int]:
        rows = await self._pool.fetch(
            "SELECT user_id, count FROM giveaway_messages WHERE giveaway_id = $1",
            giveaway_id)
        return {r["user_id"]: r["count"] for r in rows}

    async def message_count(self, giveaway_id: int, user_id: int) -> int:
        return await self._pool.fetchval(
            "SELECT count FROM giveaway_messages WHERE giveaway_id = $1 AND user_id = $2",
            giveaway_id, user_id) or 0

    # -- life cycle ---------------------------------------------------------- #

    async def due(self) -> List[Dict[str, Any]]:
        """Giveaways to draw: their time is up, or a draw a restart cut short."""
        rows = await self._pool.fetch("""
            SELECT * FROM giveaways
            WHERE (status = 'running' AND ends_at <= now())
               OR (status = 'drawing' AND claimed_at < now() - interval '2 minutes')
            ORDER BY ends_at LIMIT 50
        """)
        return [_row(r) for r in rows]

    async def claim(self, giveaway_id: int) -> Optional[Dict[str, Any]]:
        """Take the draw. None: someone else has it, or it is over."""
        return _row(await self._pool.fetchrow("""
            UPDATE giveaways SET status = 'drawing', claimed_at = now()
            WHERE id = $1 AND (status IN ('running', 'paused')
                  OR (status = 'drawing' AND claimed_at < now() - interval '2 minutes'))
            RETURNING *
        """, giveaway_id))

    async def finish(self, giveaway_id: int, winners: List[int]) -> Dict[str, Any]:
        return _row(await self._pool.fetchrow("""
            UPDATE giveaways SET status = 'ended', ended_at = now(), winner_ids = $2
            WHERE id = $1 RETURNING *
        """, giveaway_id, winners))

    async def reroll(self, giveaway_id: int, winners: List[int]) -> Dict[str, Any]:
        """Winners drawn after the end, remembered so nobody wins twice."""
        return _row(await self._pool.fetchrow(
            "UPDATE giveaways SET rerolled_ids = rerolled_ids || $2 "
            "WHERE id = $1 RETURNING *", giveaway_id, winners))

    async def set_announced(self, giveaway_id: int) -> None:
        await self._pool.execute("UPDATE giveaways SET announced = TRUE WHERE id = $1",
                                 giveaway_id)

    async def unannounced(self) -> List[Dict[str, Any]]:
        """Drawn, but the restart came before the server heard of it."""
        rows = await self._pool.fetch(
            "SELECT * FROM giveaways WHERE status = 'ended' AND NOT announced "
            "AND ended_at < now() - interval '1 minute' "
            "AND ended_at > now() - interval '1 day' LIMIT 20")
        return [_row(r) for r in rows]

    async def pause(self, giveaway_id: int) -> Optional[Dict[str, Any]]:
        return _row(await self._pool.fetchrow(
            "UPDATE giveaways SET status = 'paused', paused_at = now() "
            "WHERE id = $1 AND status = 'running' RETURNING *", giveaway_id))

    async def resume(self, giveaway_id: int) -> Optional[Dict[str, Any]]:
        """The time spent paused is given back."""
        return _row(await self._pool.fetchrow("""
            UPDATE giveaways SET status = 'running',
                ends_at = ends_at + (now() - paused_at), paused_at = NULL
            WHERE id = $1 AND status = 'paused' RETURNING *
        """, giveaway_id))

    async def purge(self, days: int) -> None:
        """Ended (or abandoned) giveaways are not kept for ever."""
        await self._pool.execute(
            "DELETE FROM giveaways WHERE COALESCE(ended_at, ends_at) "
            "< now() - make_interval(days => $1)", days)
