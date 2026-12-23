"""What the activity rewards must remember (``bot.db.activity``).

- ``activity_claims``: the gains given once (a starboard message, an invited
  member, a server boost), per reward module;
- ``activity_invites``: who invited whom, waiting for the invited member to
  have stayed long enough.

See docs/features/ACTIVITY.md.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, List, Optional


class ActivityRepository:
    """``bot.db.activity``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    async def claim(self, guild_id: int, module_id: str, source: str, ref: str, *,
                    renew_days: Optional[int] = None) -> bool:
        """Take a one-time gain. False when it was already taken, or taken less
        than ``renew_days`` ago when it renews."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchval("""
                INSERT INTO activity_claims AS c (guild_id, module_id, source, ref)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (guild_id, module_id, source, ref) DO UPDATE
                    SET claimed_at = now()
                    WHERE c.claimed_at <= now() - make_interval(days => $5::int)
                RETURNING 1
            """, guild_id, module_id, source, ref, renew_days)
        return row is not None

    async def add_invite(self, guild_id: int, member_id: int, inviter_id: int) -> None:
        """First arrival only: someone who came before never counts again."""
        async with self._pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO activity_invites (guild_id, member_id, inviter_id)
                VALUES ($1, $2, $3) ON CONFLICT DO NOTHING
            """, guild_id, member_id, inviter_id)

    async def invite_left(self, guild_id: int, member_id: int) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("""
                UPDATE activity_invites SET left_at = now()
                WHERE guild_id = $1 AND member_id = $2 AND left_at IS NULL
            """, guild_id, member_id)

    async def due_invites(self, guild_id: int, module_id: str, joined_before: datetime,
                          limit: int = 50) -> List[Dict[str, Any]]:
        """Invited members who stayed since ``joined_before`` and that
        ``module_id`` has not looked at yet, oldest first."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT i.member_id, i.inviter_id, i.joined_at FROM activity_invites i
                WHERE i.guild_id = $1 AND i.left_at IS NULL AND i.joined_at <= $3
                  AND NOT EXISTS (
                      SELECT 1 FROM activity_claims c
                      WHERE c.guild_id = $1 AND c.module_id = $2
                        AND c.source = 'invite' AND c.ref = i.member_id::text)
                ORDER BY i.joined_at LIMIT $4
            """, guild_id, module_id, joined_before, limit)
        return [dict(r) for r in rows]
