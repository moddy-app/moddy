"""Server-provided API keys (Shades P2-18, PLAN §14.3): ``guild_ai_keys``.

Exposed as ``bot.db.ai_keys`` (built on first access: not imported at start,
RAM budget). Reads and writes only; encryption lives in
``gateway/llm/keys.py`` and the rules in ``shades/own_key.py``. The key is
stored **encrypted** (AES-GCM, nonce + ciphertext); only its last four
characters are kept in clear for display. Nothing here logs a key.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

logger = logging.getLogger("moddy.database.guild_ai_keys")

_COLUMNS = ("guild_id, provider, encrypted_key, last4, status, failure_kind, "
            "last_validated_at, author_id, created_at, updated_at")


class GuildAIKeysRepository:
    """``bot.db.ai_keys``. One key per server."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    async def get(self, guild_id: int) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT {_COLUMNS} FROM guild_ai_keys WHERE guild_id = $1", int(guild_id))
        return dict(row) if row else None

    async def upsert(self, *, guild_id: int, provider: str, encrypted_key: bytes,
                     last4: str, author_id: int) -> None:
        """A newly validated key: status ``valid``, validated now."""
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO guild_ai_keys (guild_id, provider, encrypted_key, last4, status,
                                           failure_kind, last_validated_at, author_id)
                VALUES ($1, $2, $3, $4, 'valid', NULL, now(), $5)
                ON CONFLICT (guild_id) DO UPDATE SET
                    provider = EXCLUDED.provider, encrypted_key = EXCLUDED.encrypted_key,
                    last4 = EXCLUDED.last4, status = 'valid', failure_kind = NULL,
                    last_validated_at = now(), author_id = EXCLUDED.author_id,
                    updated_at = now()
                """,
                int(guild_id), provider, bytes(encrypted_key), last4, int(author_id))

    async def mark_invalid(self, guild_id: int, provider: str, kind: str) -> bool:
        """valid → invalid. True only for the call that made the switch (one
        notification per switch, even with concurrent failing turns)."""
        async with self._pool.acquire() as conn:
            result = await conn.execute(
                """
                UPDATE guild_ai_keys SET status = 'invalid', failure_kind = $3,
                       last_validated_at = now(), updated_at = now()
                WHERE guild_id = $1 AND provider = $2 AND status = 'valid'
                """,
                int(guild_id), provider, kind)
        try:
            return int(str(result).split()[-1]) > 0
        except (ValueError, IndexError):
            return False

    async def delete(self, guild_id: int) -> bool:
        async with self._pool.acquire() as conn:
            result = await conn.execute("DELETE FROM guild_ai_keys WHERE guild_id = $1",
                                        int(guild_id))
        try:
            return int(str(result).split()[-1]) > 0
        except (ValueError, IndexError):
            return False
