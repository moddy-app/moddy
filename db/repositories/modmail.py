"""Links between the two copies of a relayed modmail message.

One row = "this channel message and this DM message are the same message"
(``modmail_messages``). Ids only: the words live in Discord. Rows disappear
with their ticket (``ON DELETE CASCADE``), or with their Brocoli thread: those have
a ``thread_id`` and the thread's id as ``channel_id`` when read.
"""

from __future__ import annotations

from typing import Any, Dict, Iterable, List, Tuple, Union


#: ``channel_id``: where the channel message is, a ticket or a Brocoli thread.
_COLUMNS = ("COALESCE(channel_id, thread_id) AS channel_id, thread_id, channel_message_id, "
            "dm_message_id, from_member, user_id")


class ModmailRepository:
    """CRUD for ``modmail_messages``."""

    async def add_modmail_links(self, channel_id: int, pairs: Iterable[Tuple[int, int]],
                                *, from_member: bool, user_id: int) -> None:
        """Remember ``(channel_message_id, dm_message_id)`` pairs.

        ``user_id`` is whose DM holds the second message: several people may
        follow the same conversation."""
        rows = [(channel_id, channel_message, dm_message, from_member, user_id)
                for channel_message, dm_message in pairs]
        if not rows:
            return
        async with self.pool.acquire() as conn:
            await conn.executemany("""
                INSERT INTO modmail_messages (
                    channel_id, thread_id, channel_message_id, dm_message_id, from_member, user_id
                )
                SELECT CASE WHEN b.thread_id IS NULL THEN $1::BIGINT END, b.thread_id,
                       $2::BIGINT, $3::BIGINT, $4::BOOLEAN, $5::BIGINT
                FROM (SELECT 1) one
                LEFT JOIN brocoli_threads b ON b.thread_id = $1::BIGINT
                ON CONFLICT DO NOTHING
            """, rows)

    async def modmail_links_by_channel_message(self, message_id: int) -> List[Dict[str, Any]]:
        """The copies of a channel message, in the order they were sent."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {_COLUMNS} FROM modmail_messages WHERE channel_message_id = $1 "
                "ORDER BY dm_message_id", message_id)
        return [dict(r) for r in rows]

    async def modmail_links_by_dm_message(self, message_id: int) -> List[Dict[str, Any]]:
        """The copies of a DM message, in the order they were sent."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {_COLUMNS} FROM modmail_messages WHERE dm_message_id = $1 "
                "ORDER BY channel_message_id", message_id)
        return [dict(r) for r in rows]

    async def list_modmail_links(self, channel_id: int) -> Dict[int, Union[bool, int]]:
        """What was exchanged in one ticket, by channel message: ``False`` for
        the staff, else who wrote it (``True``, on old rows: the opener)."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT channel_message_id, from_member, user_id FROM modmail_messages "
                "WHERE channel_id = $1 ORDER BY from_member", channel_id)
        # A member's message also has copies in the other DMs: the row that
        # says who wrote it comes last and wins.
        return {r['channel_message_id']: (r['user_id'] or True) if r['from_member'] else False
                for r in rows}

    async def remove_modmail_links(self, pairs: Iterable[Tuple[int, int]]) -> None:
        """Forget copies that no longer exist."""
        rows = list(pairs)
        if not rows:
            return
        async with self.pool.acquire() as conn:
            await conn.executemany(
                "DELETE FROM modmail_messages "
                "WHERE channel_message_id = $1 AND dm_message_id = $2", rows)
