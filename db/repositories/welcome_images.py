"""Welcome images — the background picture of a welcome message.

One row per ``(guild_id, entry_id)``: the picture an admin uploaded as the
background of one ``welcome_channel`` message, already normalised by
``tools.welcome_image.prepare_background`` (cover-cropped to the banner size,
re-encoded as a small JPEG, no metadata). It lives in PostgreSQL rather than as
a Discord attachment URL, because those URLs expire.

The config (``guilds.data.modules.welcome_channel.messages[].image``) only holds
the ``sha256`` of the picture; a render reads the row and refuses it when the
hash no longer matches, so a config pointing at a replaced or missing picture
degrades to "no image" instead of showing the wrong one.

See docs/features/WELCOME_MESSAGES.md.
"""

import logging
from typing import Any, Dict, Optional, Sequence

logger = logging.getLogger('moddy.database')


def _row_to_dict(row, *, with_data: bool) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    result = {
        "guild_id": row["guild_id"],
        "entry_id": row["entry_id"],
        "sha256": row["sha256"],
        "mime": row["mime"],
        "width": row["width"],
        "height": row["height"],
        "size_bytes": row["size_bytes"],
        "created_by": row["created_by"],
        "created_at": row["created_at"],
    }
    if with_data:
        result["data"] = bytes(row["data"])
    return result


class WelcomeImageRepository:
    """CRUD for ``welcome_images``. One picture per welcome message."""

    async def get_welcome_image(self, guild_id: int, entry_id: str) -> Optional[Dict[str, Any]]:
        """The stored picture, bytes included."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM welcome_images WHERE guild_id = $1 AND entry_id = $2",
                guild_id, entry_id)
        return _row_to_dict(row, with_data=True)

    async def get_welcome_image_meta(self, guild_id: int, entry_id: str) -> Optional[Dict[str, Any]]:
        """Everything but the bytes (validation only needs to know it is there)."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT guild_id, entry_id, sha256, mime, width, height, size_bytes, "
                "created_by, created_at FROM welcome_images "
                "WHERE guild_id = $1 AND entry_id = $2",
                guild_id, entry_id)
        return _row_to_dict(row, with_data=False)

    async def put_welcome_image(self, guild_id: int, entry_id: str, *, data: bytes,
                                sha256: str, mime: str = "image/jpeg",
                                width: int, height: int,
                                created_by: Optional[int] = None) -> None:
        """Store (or replace) the picture of one welcome message."""
        async with self.pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO welcome_images
                    (guild_id, entry_id, sha256, mime, width, height, size_bytes,
                     data, created_by)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                ON CONFLICT (guild_id, entry_id) DO UPDATE SET
                    sha256 = EXCLUDED.sha256, mime = EXCLUDED.mime,
                    width = EXCLUDED.width, height = EXCLUDED.height,
                    size_bytes = EXCLUDED.size_bytes, data = EXCLUDED.data,
                    created_by = EXCLUDED.created_by, created_at = now()
                """,
                guild_id, entry_id, sha256, mime, width, height, len(data), data,
                created_by)

    async def delete_welcome_image(self, guild_id: int, entry_id: str) -> bool:
        """Drop the picture of one welcome message. True when a row went away."""
        async with self.pool.acquire() as conn:
            status = await conn.execute(
                "DELETE FROM welcome_images WHERE guild_id = $1 AND entry_id = $2",
                guild_id, entry_id)
        return status.endswith(" 1")

    async def prune_welcome_images(self, guild_id: int, keep_entry_ids: Sequence[str]) -> int:
        """Drop every picture of ``guild_id`` whose message no longer exists.

        Returns how many rows were removed. ``keep_entry_ids`` empty removes
        them all (the guild has no welcome message left).
        """
        async with self.pool.acquire() as conn:
            status = await conn.execute(
                "DELETE FROM welcome_images "
                "WHERE guild_id = $1 AND NOT (entry_id = ANY($2::text[]))",
                guild_id, list(keep_entry_ids))
        try:
            return int(status.rsplit(" ", 1)[-1])
        except (ValueError, IndexError):
            return 0
