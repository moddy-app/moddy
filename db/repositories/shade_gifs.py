"""GIF banks of the shades (PLAN §10.2, P2-14): ``shade_gifs``.

Exposed as ``bot.db.gifs``. Reads and writes only; the rules live in
``shades/gifs.py``. ``bank = 'moddy'`` rows have no guild (the team's bank);
``bank = 'guild'`` rows belong to one server and are usable once approved.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger("moddy.database.shade_gifs")

_COLUMNS = "id, bank, guild_id, url, tags, description, state, moderation, added_by, created_at"


def _row(record) -> Dict[str, Any]:
    data = dict(record)
    data["tags"] = list(data.get("tags") or [])
    if isinstance(data.get("moderation"), str):
        data["moderation"] = json.loads(data["moderation"])
    return data


class ShadeGifsRepository:
    """``bot.db.gifs``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    async def add_guild(self, *, guild_id: int, url: str, tags: Sequence[str],
                        description: str, added_by: int) -> Optional[Dict[str, Any]]:
        """A pending server GIF; None when this server already has this URL."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                f"""INSERT INTO shade_gifs (bank, guild_id, url, tags, description, added_by)
                    VALUES ('guild', $1, $2, $3::text[], $4, $5)
                    ON CONFLICT DO NOTHING RETURNING {_COLUMNS}""",
                guild_id, url, list(tags), description, added_by)
        return _row(row) if row else None

    async def set_state(self, gif_id: int, state: str, moderation: Optional[dict]) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "UPDATE shade_gifs SET state = $2, moderation = $3::jsonb WHERE id = $1",
                gif_id, state, json.dumps(moderation) if moderation is not None else None)

    async def list_guild(self, guild_id: int) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {_COLUMNS} FROM shade_gifs WHERE bank = 'guild' AND guild_id = $1 "
                "ORDER BY id", guild_id)
        return [_row(r) for r in rows]

    async def count_guild(self, guild_id: int) -> int:
        async with self._pool.acquire() as conn:
            return int(await conn.fetchval(
                "SELECT count(*) FROM shade_gifs WHERE bank = 'guild' AND guild_id = $1",
                guild_id) or 0)

    async def delete_guild(self, guild_id: int, gif_id: int) -> bool:
        async with self._pool.acquire() as conn:
            status = await conn.execute(
                "DELETE FROM shade_gifs WHERE id = $1 AND bank = 'guild' AND guild_id = $2",
                gif_id, guild_id)
        return status.endswith(" 1")

    async def candidates(self, guild_id: int, tag: str, banks: Sequence[str]) -> List[Dict[str, Any]]:
        """Approved GIFs with ``tag`` from the enabled banks (this server's + Moddy's)."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"""SELECT {_COLUMNS} FROM shade_gifs
                    WHERE state = 'approved' AND $2 = ANY(tags) AND bank = ANY($3::text[])
                      AND (bank = 'moddy' OR guild_id = $1)
                    LIMIT 200""",
                guild_id, tag, list(banks))
        return [_row(r) for r in rows]
