"""Shade skills (PLAN §5.5, P2-15): ``shade_skills``.

Exposed as ``bot.db.skills`` (built on first access: not imported at start,
RAM budget). Reads and writes only; the rules live in ``shades/skills.py``.
``guild_id IS NULL`` rows are the common skills, copied from
``shades/skills/*.md`` at startup (the files stay the source of truth); the
other rows are one server's skills, written through ``/config`` (or the
dashboard, through the bot's contract) after the check.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger("moddy.database.shade_skills")

_COLUMNS = ("id, guild_id, name, description, when_text, audience, language, content, "
            "version, author_id, created_at, updated_at")


class ShadeSkillsRepository:
    """``bot.db.skills``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    async def list_common(self) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {_COLUMNS} FROM shade_skills WHERE guild_id IS NULL ORDER BY name")
        return [dict(r) for r in rows]

    async def upsert_common(self, *, name: str, description: str, when: str, audience: str,
                            language: str, content: str, version: str) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO shade_skills (guild_id, name, description, when_text, audience,
                                             language, content, version)
                   VALUES (NULL, $1, $2, $3, $4, $5, $6, $7)
                   ON CONFLICT ((COALESCE(guild_id, 0)), name) DO UPDATE SET
                       description = EXCLUDED.description, when_text = EXCLUDED.when_text,
                       audience = EXCLUDED.audience, language = EXCLUDED.language,
                       content = EXCLUDED.content, version = EXCLUDED.version,
                       updated_at = now()""",
                name, description, when, audience, language, content, version)

    async def delete_common(self, name: str) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM shade_skills WHERE guild_id IS NULL AND name = $1", name)

    async def list_guild(self, guild_id: int) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {_COLUMNS} FROM shade_skills WHERE guild_id = $1 ORDER BY name",
                guild_id)
        return [dict(r) for r in rows]

    async def upsert_guild(self, *, guild_id: int, name: str, description: str, when: str,
                           audience: str, content: str, version: str, author_id: int,
                           language: str = "") -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """INSERT INTO shade_skills (guild_id, name, description, when_text, audience,
                                             language, content, version, author_id)
                   VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9)
                   ON CONFLICT ((COALESCE(guild_id, 0)), name) DO UPDATE SET
                       description = EXCLUDED.description, when_text = EXCLUDED.when_text,
                       audience = EXCLUDED.audience, language = EXCLUDED.language,
                       content = EXCLUDED.content, version = EXCLUDED.version,
                       author_id = EXCLUDED.author_id, updated_at = now()""",
                guild_id, name, description, when, audience, language, content, version,
                author_id)

    async def delete_guild(self, guild_id: int, name: str) -> bool:
        async with self._pool.acquire() as conn:
            status = await conn.execute(
                "DELETE FROM shade_skills WHERE guild_id = $1 AND name = $2", guild_id, name)
        return status.endswith(" 1")

    async def get(self, guild_id: Optional[int], name: str) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT {_COLUMNS} FROM shade_skills WHERE COALESCE(guild_id, 0) = $1 "
                "AND name = $2", int(guild_id or 0), name)
        return dict(row) if row else None
