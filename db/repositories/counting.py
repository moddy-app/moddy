"""The counting game (``counting_state``, ``counting_scores``), as ``bot.db.counting``.

One state row per server (where the count is, who counted last) and one score
row per member who counted. See docs/features/COUNTING.md.
"""

from __future__ import annotations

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
            "SELECT current, last_user_id FROM counting_state WHERE guild_id = $1", guild_id)
        return dict(row) if row else {"current": 0, "last_user_id": None}

    async def count(self, guild_id: int, user_id: int, number: int) -> int:
        """Record a right number. Returns how many the member has counted."""
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("""
                    INSERT INTO counting_state (guild_id, current, last_user_id)
                    VALUES ($1, $2, $3)
                    ON CONFLICT (guild_id) DO UPDATE SET
                        current = $2, last_user_id = $3, updated_at = now()
                """, guild_id, number, user_id)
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
