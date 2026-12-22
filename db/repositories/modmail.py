"""Links between the two copies of a relayed modmail message.

One row = "this channel message and this DM message are the same message"
(``modmail_messages``). Ids only: the words live in Discord. Rows disappear
with their ticket (``ON DELETE CASCADE``).
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Tuple


class ModmailRepository:
    """CRUD for ``modmail_messages``."""

    async def add_modmail_links(self, channel_id: int, pairs: Iterable[Tuple[int, int]],
                                *, from_member: bool) -> None:
        """Remember ``(channel_message_id, dm_message_id)`` pairs."""
        rows = [(channel_id, channel_message, dm_message, from_member)
                for channel_message, dm_message in pairs]
        if not rows:
            return
        async with self.pool.acquire() as conn:
            await conn.executemany("""
                INSERT INTO modmail_messages (
                    channel_id, channel_message_id, dm_message_id, from_member
                ) VALUES ($1, $2, $3, $4)
                ON CONFLICT DO NOTHING
            """, rows)

    async def modmail_links_by_channel_message(self, message_id: int) -> List[Dict[str, Any]]:
        """The copies of a channel message, in the order they were sent."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM modmail_messages WHERE channel_message_id = $1 "
                "ORDER BY dm_message_id", message_id)
        return [dict(r) for r in rows]

    async def modmail_links_by_dm_message(self, message_id: int) -> List[Dict[str, Any]]:
        """The copies of a DM message, in the order they were sent."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM modmail_messages WHERE dm_message_id = $1 "
                "ORDER BY channel_message_id", message_id)
        return [dict(r) for r in rows]

    async def list_modmail_links(self, channel_id: int) -> Dict[int, bool]:
        """``{channel_message_id: from_member}`` for one ticket: what was exchanged."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT channel_message_id, from_member FROM modmail_messages "
                "WHERE channel_id = $1", channel_id)
        return {r['channel_message_id']: r['from_member'] for r in rows}

    async def remove_modmail_links(self, pairs: Iterable[Tuple[int, int]]) -> None:
        """Forget copies that no longer exist."""
        rows = list(pairs)
        if not rows:
            return
        async with self.pool.acquire() as conn:
            await conn.executemany(
                "DELETE FROM modmail_messages "
                "WHERE channel_message_id = $1 AND dm_message_id = $2", rows)
