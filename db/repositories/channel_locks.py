"""Channels Moddy has locked — one row per locked channel (``channel_locks``).

A lock changes a channel's permission overwrites; the row is what makes it
reversible. It holds the ``snapshot`` of every overwrite the lock touched (what
it said before), so ``/unlock`` puts back exactly that, and ``unlock_at`` for a
lock with a duration.

**Nothing lives in memory.** A scheduled unlock is a row whose ``unlock_at`` is
in the past or the future; the sweeper's next pass claims whatever came due, so
a restart loses nothing and a lock that expired while the bot was down is
lifted on the first pass.

The row is also the answer to "was this channel locked by Moddy?": ``/unlock``
refuses to touch permissions Moddy did not set.

See docs/features/CHANNEL_MODERATION.md.
"""

import json
import logging
from datetime import datetime
from typing import Any, Dict, List, Optional

logger = logging.getLogger('moddy.database')

#: Wait this long before the sweeper retries an unlock that failed.
RETRY_AFTER_SQL = "5 minutes"


def _row_to_dict(row) -> Dict[str, Any]:
    snapshot = row["snapshot"]
    if isinstance(snapshot, str):
        try:
            snapshot = json.loads(snapshot)
        except ValueError:
            snapshot = {}
    return {
        "channel_id": row["channel_id"],
        "guild_id": row["guild_id"],
        "locked_by": row["locked_by"],
        "reason": row["reason"],
        "locked_at": row["locked_at"],
        "unlock_at": row["unlock_at"],
        "snapshot": snapshot or {},
        "notice_message_id": row["notice_message_id"],
        "attempts": row["attempts"],
    }


class ChannelLockRepository:
    """Locked channels (``channel_locks``)."""

    async def create_channel_lock(self, channel_id: int, guild_id: int, *,
                                  locked_by: int, reason: Optional[str],
                                  unlock_at: Optional[datetime],
                                  snapshot: Dict[str, Any]) -> bool:
        """Record a lock. ``False`` when the channel already has one.

        Written BEFORE the overwrites change, so a crash half way through still
        leaves something ``/unlock`` can restore from.
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                INSERT INTO channel_locks (
                    channel_id, guild_id, locked_by, reason, unlock_at, snapshot
                ) VALUES ($1, $2, $3, $4, $5, $6::jsonb)
                ON CONFLICT (channel_id) DO NOTHING
                RETURNING channel_id
            """, channel_id, guild_id, locked_by, reason, unlock_at, json.dumps(snapshot))
        return row is not None

    async def get_channel_lock(self, channel_id: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM channel_locks WHERE channel_id = $1", channel_id)
        return _row_to_dict(row) if row else None

    async def set_channel_lock_notice(self, channel_id: int, message_id: int) -> None:
        """Remember the "this channel is locked" message, to take it down on unlock."""
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE channel_locks SET notice_message_id = $2 WHERE channel_id = $1",
                channel_id, message_id)

    async def delete_channel_lock(self, channel_id: int) -> bool:
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                "DELETE FROM channel_locks WHERE channel_id = $1", channel_id)
        return result.endswith("1")

    async def claim_due_channel_locks(self, limit: int = 25) -> List[Dict[str, Any]]:
        """Locks whose time is up, pushed back a few minutes so a failed unlock
        is retried later instead of on every sweep. The row is only deleted once
        the permissions really went back."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                UPDATE channel_locks SET
                    attempts    = attempts + 1,
                    retry_after = now() + interval '{RETRY_AFTER_SQL}'
                WHERE channel_id IN (
                    SELECT channel_id FROM channel_locks
                    WHERE unlock_at IS NOT NULL AND unlock_at <= now()
                      AND (retry_after IS NULL OR retry_after <= now())
                    ORDER BY unlock_at
                    LIMIT $1
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING *
            """, limit)
        return [_row_to_dict(row) for row in rows]
