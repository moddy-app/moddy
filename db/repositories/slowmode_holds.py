"""Manual slowmodes that pause the adaptive slowmode (``channel_slowmode_holds``).

``/slowmode`` on a channel the Adaptive Slowmode module watches would be undone
at the next activity change. A *hold* says "a moderator set this by hand: leave
it alone". One row per held channel, deleted when the moderator removes the
slowmode (``/slowmode 0``) or when somebody changes it by hand afterwards.

Stored (not in memory) so the pause survives a restart: otherwise the module
would wake up unaware of the hold and overwrite the manual value.

See docs/features/CHANNEL_MODERATION.md.
"""

import logging
from typing import Dict, Optional

logger = logging.getLogger('moddy.database')


class SlowmodeHoldRepository:
    """Held channels (``channel_slowmode_holds``)."""

    async def set_slowmode_hold(self, channel_id: int, guild_id: int, *,
                                delay: int, set_by: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO channel_slowmode_holds (channel_id, guild_id, delay, set_by)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (channel_id) DO UPDATE SET
                    guild_id = EXCLUDED.guild_id, delay = EXCLUDED.delay,
                    set_by = EXCLUDED.set_by, set_at = now()
            """, channel_id, guild_id, delay, set_by)

    async def delete_slowmode_hold(self, channel_id: int) -> bool:
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                "DELETE FROM channel_slowmode_holds WHERE channel_id = $1", channel_id)
        return result.endswith("1")

    async def get_slowmode_hold(self, channel_id: int) -> Optional[int]:
        async with self.pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT delay FROM channel_slowmode_holds WHERE channel_id = $1", channel_id)

    async def list_slowmode_holds(self, guild_id: int) -> Dict[int, int]:
        """``{channel_id: delay}`` for a guild (read when its module loads)."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT channel_id, delay FROM channel_slowmode_holds WHERE guild_id = $1",
                guild_id)
        return {row["channel_id"]: row["delay"] for row in rows}
