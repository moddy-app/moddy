"""Forum posts of the server logs (``log_forum_posts``).

A log category bound to a forum channel writes in a post of its own. The post
is created when the forum is chosen, then reused: its id is stored so a restart (or a
post Discord archived, which leaves the gateway cache) never creates a second
one.

Kept out of ``guilds.data.modules.logs`` on purpose: ``/config`` and the
dashboard rewrite that object as a whole and would drop an id written between
their read and their save.

See docs/features/LOGS.md.
"""

import logging
from typing import Optional

logger = logging.getLogger('moddy.database')


class LogForumPostRepository:
    """One post per ``(forum, category)`` (``log_forum_posts``)."""

    async def get_log_post(self, forum_id: int, category: str) -> Optional[int]:
        async with self.pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT thread_id FROM log_forum_posts "
                "WHERE forum_id = $1 AND category = $2", forum_id, category)

    async def set_log_post(self, forum_id: int, category: str, *,
                           guild_id: int, thread_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO log_forum_posts (forum_id, category, guild_id, thread_id)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (forum_id, category) DO UPDATE SET
                    guild_id = EXCLUDED.guild_id, thread_id = EXCLUDED.thread_id,
                    created_at = now()
            """, forum_id, category, guild_id, thread_id)

    async def delete_log_posts(self, forum_id: int) -> None:
        """Forget every post of a forum that was deleted."""
        async with self.pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM log_forum_posts WHERE forum_id = $1", forum_id)
