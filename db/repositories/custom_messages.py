"""Custom messages (MDY-231): what was sent, the templates, the drafts.

``custom_messages`` is the history and what makes a message editable: one row
per message Moddy posted for a server, holding its current content. The
dashboard's backend reads it and owns the CRUD of ``custom_message_templates``;
only the bot writes ``custom_messages``. ``custom_message_drafts`` is the
message being composed with ``/message``: the buttons under its preview find it
again after a restart.

See docs/features/CUSTOM_MESSAGES.md.
"""

import json
import logging
import uuid
from typing import Any, Dict, List, Optional

logger = logging.getLogger('moddy.database')

#: A draft nobody sent or cancelled is dropped after this long.
DRAFT_TTL_SQL = "24 hours"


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
    """``custom_messages``, ``custom_message_templates``, ``custom_message_drafts``."""

    # -- sent messages ----------------------------------------------------- #

    async def save_custom_message(self, message_id: int, guild_id: int, channel_id: int,
                                  payload: Dict[str, Any], *, author_id: int,
                                  source: str) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO custom_messages (
                    message_id, guild_id, channel_id, payload, author_id, source
                ) VALUES ($1, $2, $3, $4::jsonb, $5, $6)
                ON CONFLICT (message_id) DO NOTHING
            """, message_id, guild_id, channel_id, json.dumps(payload), author_id, source)

    async def get_custom_message(self, guild_id: int,
                                 message_id: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                "SELECT * FROM custom_messages "
                "WHERE message_id = $1 AND guild_id = $2 AND deleted_at IS NULL",
                message_id, guild_id))

    async def list_custom_messages(self, guild_id: int,
                                   limit: int = 25) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM custom_messages WHERE guild_id = $1 AND deleted_at IS NULL "
                "ORDER BY created_at DESC LIMIT $2", guild_id, limit)
        return [_row(r) for r in rows]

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

    # -- templates (written by the backend) -------------------------------- #

    async def list_message_templates(self, guild_id: int) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM custom_message_templates WHERE guild_id = $1 ORDER BY name",
                guild_id)
        return [_row(r) for r in rows]

    async def get_message_template(self, guild_id: int,
                                   reference: str) -> Optional[Dict[str, Any]]:
        """By id (what autocomplete sends) or by name (typed in a text command)."""
        try:
            column, key = "id = $1", uuid.UUID(str(reference))
        except ValueError:
            column, key = "lower(name) = lower($1)", str(reference).strip()
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                f"SELECT * FROM custom_message_templates WHERE {column} AND guild_id = $2 "
                "ORDER BY name LIMIT 1", key, guild_id))

    # -- drafts of /message ------------------------------------------------ #

    async def create_message_draft(self, guild_id: int, user_id: int, channel_id: int,
                                   payload: Dict[str, Any],
                                   message_id: Optional[int] = None) -> str:
        draft_id = uuid.uuid4()
        async with self.pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM custom_message_drafts "
                f"WHERE created_at < now() - INTERVAL '{DRAFT_TTL_SQL}'")
            await conn.execute("""
                INSERT INTO custom_message_drafts (
                    id, guild_id, user_id, channel_id, message_id, payload
                ) VALUES ($1, $2, $3, $4, $5, $6::jsonb)
            """, draft_id, guild_id, user_id, channel_id, message_id, json.dumps(payload))
        return draft_id.hex

    async def get_message_draft(self, draft_id: str) -> Optional[Dict[str, Any]]:
        try:
            key = uuid.UUID(draft_id)
        except ValueError:
            return None
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                "SELECT * FROM custom_message_drafts WHERE id = $1 "
                f"AND created_at > now() - INTERVAL '{DRAFT_TTL_SQL}'", key))

    async def set_message_draft(self, draft_id: str, payload: Dict[str, Any]) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "UPDATE custom_message_drafts SET payload = $2::jsonb WHERE id = $1",
                uuid.UUID(draft_id), json.dumps(payload))

    async def delete_message_draft(self, draft_id: str) -> bool:
        """``False`` when it was already gone (sent or cancelled by another click)."""
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                "DELETE FROM custom_message_drafts WHERE id = $1", uuid.UUID(draft_id))
        return result.endswith("1")
