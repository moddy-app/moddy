"""The team's threads of the conversations with Brocoli in DMs (``brocoli_threads``).

One row per person and server. The ids of the relayed messages are in
``modmail_messages``, and go with the row (``ON DELETE CASCADE``).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional


class BrocoliRepository:
    async def get_brocoli_thread(self, thread_id: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM brocoli_threads WHERE thread_id = $1", thread_id)
        return dict(row) if row else None

    async def find_brocoli_thread(self, user_id: int, guild_id: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM brocoli_threads WHERE user_id = $1 AND guild_id = $2",
                user_id, guild_id)
        return dict(row) if row else None

    async def list_brocoli_threads(self, user_id: int) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM brocoli_threads WHERE user_id = $1", user_id)
        return [dict(r) for r in rows]

    async def save_brocoli_thread(self, thread_id: int, user_id: int, guild_id: int,
                                  own: bool) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO brocoli_threads (thread_id, user_id, guild_id, own) "
                "VALUES ($1, $2, $3, $4)", thread_id, user_id, guild_id, own)

    async def set_brocoli_team(self, thread_id: int, team: bool) -> bool:
        """Who answers: the team or Brocoli. ``False`` when it was so already."""
        async with self.pool.acquire() as conn:
            return await conn.fetchval(
                "UPDATE brocoli_threads SET team = $2 WHERE thread_id = $1 AND team <> $2 "
                "RETURNING TRUE", thread_id, team) is not None

    async def delete_brocoli_thread(self, thread_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("DELETE FROM brocoli_threads WHERE thread_id = $1", thread_id)
