"""Custom messages (MDY-231): what was sent, and the templates.

``custom_messages`` is the history and what makes a message editable: one row
per message Moddy posted for a server, holding its current content. Only the
bot writes it; the dashboard's backend reads it, and owns
``custom_message_templates``.

See docs/features/CUSTOM_MESSAGES.md.
"""

import json
import logging
from typing import Any, Dict, Optional

logger = logging.getLogger('moddy.database')


def _row(row) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    data = dict(row)
    if isinstance(data.get("payload"), str):
        try:
            data["payload"] = json.loads(data["payload"])
        except ValueError:
            data["payload"] = {}
    return data


class CustomMessageRepository:
    """``custom_messages``."""

    # -- sent messages ----------------------------------------------------- #

    async def save_custom_message(self, message_id: int, guild_id: int, channel_id: int,
                                  payload: Dict[str, Any], *, author_id: int,
                                  source: str, webhook_id: Optional[int] = None) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO custom_messages (
                    message_id, guild_id, channel_id, payload, author_id, source, webhook_id
                ) VALUES ($1, $2, $3, $4::jsonb, $5, $6, $7)
                ON CONFLICT (message_id) DO NOTHING
            """, message_id, guild_id, channel_id, json.dumps(payload), author_id, source,
                webhook_id)

    async def get_custom_message(self, guild_id: int,
                                 message_id: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                "SELECT * FROM custom_messages "
                "WHERE message_id = $1 AND guild_id = $2 AND deleted_at IS NULL",
                message_id, guild_id))

    async def update_custom_message(self, message_id: int, payload: Dict[str, Any], *,
                                    user_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE custom_messages
                SET payload = $2::jsonb, updated_by = $3, updated_at = now()
                WHERE message_id = $1
            """, message_id, json.dumps(payload), user_id)

    async def mark_custom_message_deleted(self, message_id: int) -> None:
        """The message is gone from Discord: keep its row, stop offering it."""
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE custom_messages SET deleted_at = now() WHERE message_id = $1",
                message_id)
