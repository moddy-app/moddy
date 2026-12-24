"""Member XP (``member_levels``), as ``bot.db.levels``.

One row per member and server. Only the XP is stored: the level is computed
from it (``core/levels/scale.py``). A member who leaves keeps the row with
``present = FALSE``, so coming back restores the level while the leaderboard
only shows people who are there. See docs/features/LEVELS.md.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Tuple


class LevelsRepository:
    """``bot.db.levels``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    async def add_xp(self, guild_id: int, member_id: int, delta: int, *, cap: int,
                     active: bool = False) -> Tuple[int, int]:
        """Add (or remove, never under 0) XP. Returns ``(before, after)``.

        ``cap`` stops a gain, it never takes away XP a member already has.
        ``active``: the gain proves the member wrote or talked just now.
        """
        return await self._change(guild_id, member_id, delta=delta, value=None,
                                  cap=cap, active=active)

    async def set_xp(self, guild_id: int, member_id: int, value: int) -> Tuple[int, int]:
        """Set the XP to exactly ``value``. Returns ``(before, after)``."""
        return await self._change(guild_id, member_id, delta=0, value=max(0, value),
                                  cap=0, active=False)

    # -- the server's own card background ------------------------------- #

    async def get_card_image(self, guild_id: int) -> Optional[bytes]:
        async with self._pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT image FROM level_card_images WHERE guild_id = $1", guild_id)

    async def has_card_image(self, guild_id: int) -> bool:
        async with self._pool.acquire() as conn:
            return bool(await conn.fetchval(
                "SELECT 1 FROM level_card_images WHERE guild_id = $1", guild_id))

    async def set_card_image(self, guild_id: int, image: bytes) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO level_card_images (guild_id, image) VALUES ($1, $2)
                ON CONFLICT (guild_id) DO UPDATE SET image = $2, updated_at = now()
            """, guild_id, image)

    async def _change(self, guild_id: int, member_id: int, *, delta: int,
                      value: Optional[int], cap: int, active: bool) -> Tuple[int, int]:
        async with self._pool.acquire() as conn:
            # The row almost always exists: one round trip. Two passes cover
            # its creation, including by a concurrent gain.
            for _ in range(2):
                row = await conn.fetchrow("""
                    UPDATE member_levels m SET
                        xp = CASE
                            WHEN $4::bigint IS NOT NULL THEN $4::bigint
                            WHEN $3::bigint > 0
                                THEN GREATEST(o.xp, LEAST(o.xp + $3::bigint, $5::bigint))
                            ELSE GREATEST(0, o.xp + $3::bigint)
                        END,
                        last_activity_at = CASE WHEN $6::boolean THEN now()
                                                ELSE m.last_activity_at END,
                        present = TRUE,
                        updated_at = now()
                    FROM (SELECT xp FROM member_levels
                          WHERE guild_id = $1 AND member_id = $2 FOR UPDATE) o
                    WHERE m.guild_id = $1 AND m.member_id = $2
                    RETURNING o.xp AS before, m.xp AS after
                """, guild_id, member_id, delta, value, cap, active)
                if row is not None:
                    return row["before"], row["after"]
                await conn.execute("""
                    INSERT INTO member_levels (guild_id, member_id) VALUES ($1, $2)
                    ON CONFLICT DO NOTHING
                """, guild_id, member_id)
        raise RuntimeError("member_levels row vanished while changing it")

    async def touch(self, guild_id: int, member_id: int) -> None:
        """The member was active without earning (excluded channel, source off)."""
        async with self._pool.acquire() as conn:
            await conn.execute("""
                UPDATE member_levels SET last_activity_at = now()
                WHERE guild_id = $1 AND member_id = $2
            """, guild_id, member_id)

    async def touch_all(self, guild_id: int) -> None:
        """Restart everyone's inactivity clock (the module was not watching)."""
        async with self._pool.acquire() as conn:
            await conn.execute("""
                UPDATE member_levels SET last_activity_at = now() WHERE guild_id = $1
            """, guild_id)

    async def get(self, guild_id: int, member_id: int) -> Dict[str, Any]:
        """``{xp, rank, last_activity_at}``; ``rank`` is None without XP."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT m.xp, m.last_activity_at,
                       (SELECT count(*) + 1 FROM member_levels o
                        WHERE o.guild_id = $1 AND o.present AND o.xp > m.xp) AS rank
                FROM member_levels m WHERE m.guild_id = $1 AND m.member_id = $2
            """, guild_id, member_id)
        if row is None or not row["xp"]:
            return {"xp": 0, "rank": None,
                    "last_activity_at": row["last_activity_at"] if row else None}
        return dict(row)

    async def top(self, guild_id: int, *, limit: int, offset: int = 0) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT member_id, xp FROM member_levels
                WHERE guild_id = $1 AND present AND xp > 0
                ORDER BY xp DESC, member_id LIMIT $2 OFFSET $3
            """, guild_id, limit, offset)
        return [dict(r) for r in rows]

    async def count(self, guild_id: int) -> int:
        async with self._pool.acquire() as conn:
            return await conn.fetchval("""
                SELECT count(*) FROM member_levels WHERE guild_id = $1 AND present AND xp > 0
            """, guild_id)

    async def set_present(self, guild_id: int, member_id: int, present: bool) -> None:
        """Joined or left. Coming back also restarts the inactivity clock."""
        async with self._pool.acquire() as conn:
            await conn.execute("""
                UPDATE member_levels SET present = $3,
                    last_activity_at = CASE WHEN $3 THEN now() ELSE last_activity_at END
                WHERE guild_id = $1 AND member_id = $2
            """, guild_id, member_id, present)

    async def delete(self, guild_id: int, member_id: int) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("DELETE FROM member_levels WHERE guild_id = $1 AND member_id = $2",
                               guild_id, member_id)

    async def decay(self, guild_id: int, *, after_days: int, amount: int, percent: bool,
                    floor_xp: int, limit: int) -> List[Dict[str, Any]]:
        """One day of inactivity loss for up to ``limit`` members.

        A member loses at most once a day, however often this runs; days when
        Moddy was off are not caught up. Returns ``{member_id, before, after}``.
        """
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                UPDATE member_levels m SET
                    xp = GREATEST($5::bigint, o.xp - CASE WHEN $4::boolean
                        THEN GREATEST(1, o.xp * $3::bigint / 100) ELSE $3::bigint END),
                    decayed_at = now(), updated_at = now()
                FROM (SELECT member_id, xp FROM member_levels
                      WHERE guild_id = $1 AND present AND xp > $5::bigint
                        AND last_activity_at < now() - make_interval(days => $2)
                        AND (decayed_at IS NULL OR decayed_at < now() - interval '1 day')
                      ORDER BY member_id LIMIT $6 FOR UPDATE SKIP LOCKED) o
                WHERE m.guild_id = $1 AND m.member_id = o.member_id
                RETURNING m.member_id, o.xp AS before, m.xp AS after
            """, guild_id, after_days, amount, percent, floor_xp, limit)
        return [dict(r) for r in rows]
