"""The counting game (``counting_state``, ``counting_scores``), as ``bot.db.counting``.

One state row per server (where the count is, who counted last), one score row
per member who counted and one per member and week. A week is named by its
Monday (``core.counting.rules.week_start``). See docs/features/COUNTING.md.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Dict, List, Optional


class CountingRepository:
    """``bot.db.counting``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    async def state(self, guild_id: int) -> Dict[str, Any]:
        """Where the server's count is. A server that never counted is at 0."""
        row = await self._pool.fetchrow(
            "SELECT current, last_user_id, week_awarded, week_winner_id "
            "FROM counting_state WHERE guild_id = $1", guild_id)
        return dict(row) if row else {"current": 0, "last_user_id": None,
                                      "week_awarded": None, "week_winner_id": None}

    async def count(self, guild_id: int, user_id: int, number: int, week: date) -> int:
        """Record a right number. Returns how many the member has counted."""
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("""
                    INSERT INTO counting_state (guild_id, current, last_user_id)
                    VALUES ($1, $2, $3)
                    ON CONFLICT (guild_id) DO UPDATE SET
                        current = $2, last_user_id = $3, updated_at = now()
                """, guild_id, number, user_id)
                await conn.execute("""
                    INSERT INTO counting_weekly (guild_id, week, user_id, count)
                    VALUES ($1, $2, $3, 1)
                    ON CONFLICT (guild_id, week, user_id) DO UPDATE SET
                        count = counting_weekly.count + 1
                """, guild_id, week, user_id)
                return await conn.fetchval("""
                    INSERT INTO counting_scores (guild_id, user_id, count) VALUES ($1, $2, 1)
                    ON CONFLICT (guild_id, user_id) DO UPDATE SET
                        count = counting_scores.count + 1, updated_at = now()
                    RETURNING count
                """, guild_id, user_id)

    async def set_count(self, guild_id: int, current: int) -> None:
        """Set the count by hand (taking over from another bot). Anyone may
        write the next number."""
        await self._pool.execute("""
            INSERT INTO counting_state (guild_id, current) VALUES ($1, $2)
            ON CONFLICT (guild_id) DO UPDATE SET
                current = $2, last_user_id = NULL, updated_at = now()
        """, guild_id, current)

    async def top(self, guild_id: int, limit: int = 10) -> List[Dict[str, Any]]:
        rows = await self._pool.fetch(
            "SELECT user_id, count FROM counting_scores WHERE guild_id = $1 AND count > 0 "
            "ORDER BY count DESC, user_id LIMIT $2", guild_id, limit)
        return [dict(r) for r in rows]

    async def participants(self, guild_id: int) -> int:
        return await self._pool.fetchval(
            "SELECT COUNT(*) FROM counting_scores WHERE guild_id = $1 AND count > 0",
            guild_id)

    async def member(self, guild_id: int, user_id: int) -> Dict[str, Optional[int]]:
        """``count`` and ``rank`` (None before a first number)."""
        row = await self._pool.fetchrow("""
            SELECT s.count, (
                       SELECT COUNT(*) + 1 FROM counting_scores o
                       WHERE o.guild_id = s.guild_id
                         AND (o.count > s.count
                              OR (o.count = s.count AND o.user_id < s.user_id))
                   ) AS rank
            FROM counting_scores s
            WHERE s.guild_id = $1 AND s.user_id = $2 AND s.count > 0
        """, guild_id, user_id)
        return dict(row) if row else {"count": 0, "rank": None}

    async def scores(self, guild_id: int) -> Dict[int, int]:
        """Every member's score (the draw of a giveaway that asks for one)."""
        rows = await self._pool.fetch(
            "SELECT user_id, count FROM counting_scores WHERE guild_id = $1", guild_id)
        return {r["user_id"]: r["count"] for r in rows}

    # -- the week ----------------------------------------------------------- #

    async def week_top(self, guild_id: int, week: date, limit: int = 10) -> List[Dict[str, Any]]:
        rows = await self._pool.fetch(
            "SELECT user_id, count FROM counting_weekly WHERE guild_id = $1 AND week = $2 "
            "ORDER BY count DESC, user_id LIMIT $3", guild_id, week, limit)
        return [dict(r) for r in rows]

    async def week_participants(self, guild_id: int, week: date) -> int:
        return await self._pool.fetchval(
            "SELECT COUNT(*) FROM counting_weekly WHERE guild_id = $1 AND week = $2",
            guild_id, week)

    async def week_member(self, guild_id: int, user_id: int,
                          week: date) -> Dict[str, Optional[int]]:
        """``count`` and ``rank`` in one week (None before a first number)."""
        row = await self._pool.fetchrow("""
            SELECT s.count, (
                       SELECT COUNT(*) + 1 FROM counting_weekly o
                       WHERE o.guild_id = s.guild_id AND o.week = s.week
                         AND (o.count > s.count
                              OR (o.count = s.count AND o.user_id < s.user_id))
                   ) AS rank
            FROM counting_weekly s
            WHERE s.guild_id = $1 AND s.user_id = $2 AND s.week = $3
        """, guild_id, user_id, week)
        return dict(row) if row else {"count": 0, "rank": None}

    async def playing_guilds(self) -> List[int]:
        """Servers that have counted at least once."""
        rows = await self._pool.fetch("SELECT guild_id FROM counting_state")
        return [r["guild_id"] for r in rows]

    async def claim_week(self, guild_id: int, week: date, winner_id: Optional[int]) -> bool:
        """Take the right to announce this week's winner: True only once."""
        return await self._pool.fetchval("""
            UPDATE counting_state SET week_awarded = $2, week_winner_id = $3
            WHERE guild_id = $1 AND (week_awarded IS NULL OR week_awarded < $2)
            RETURNING TRUE
        """, guild_id, week, winner_id) is True

    async def purge_weeks(self, before: date) -> None:
        await self._pool.execute("DELETE FROM counting_weekly WHERE week < $1", before)
