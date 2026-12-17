"""Message vault key tables (``bot.db.vault``, a namespace, not a mixin).

The tables hold **keys only**, each wrapped by the master key (env
``MESSAGE_VAULT_MASTER_KEY``) — never a message, never a user id in clear
(users appear as an HMAC pseudonym). Erasing is a ``DELETE`` here: the
encrypted packets stored on Discord become unreadable at once.

Schema in ``db/base.py`` and docs/infra/DATABASE.md; design in
docs/features/MESSAGE_VAULT.md. Every query is parameterised.
"""

from __future__ import annotations

import logging
from datetime import date
from typing import Dict, List, Optional, Tuple

logger = logging.getLogger("moddy.database.message_vault")

#: ``message_vault_blocks`` sentinels: guild 0 = every server, empty pseudonym
#: = every user of the server.
ALL_GUILDS = 0
ALL_USERS = b""


class MessageVaultRepository:
    """``bot.db.vault``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    # ------------------------------------------------------------------ #
    # Day / guild / user keys
    # ------------------------------------------------------------------ #

    async def get_day_key(self, day: date) -> Optional[bytes]:
        async with self._pool.acquire() as conn:
            value = await conn.fetchval(
                "SELECT wrapped FROM message_vault_day_keys WHERE day = $1", day)
        return bytes(value) if value is not None else None

    async def create_day_key(self, day: date, wrapped: bytes) -> bytes:
        """Insert unless another writer won; returns the stored key either way."""
        async with self._pool.acquire() as conn:
            value = await conn.fetchval("""
                WITH ins AS (
                    INSERT INTO message_vault_day_keys (day, wrapped) VALUES ($1, $2)
                    ON CONFLICT (day) DO NOTHING RETURNING wrapped)
                SELECT wrapped FROM ins
                UNION ALL SELECT wrapped FROM message_vault_day_keys WHERE day = $1
                LIMIT 1
            """, day, wrapped)
        return bytes(value)

    async def delete_day_keys_before(self, day: date) -> List[date]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                "DELETE FROM message_vault_day_keys WHERE day < $1 RETURNING day", day)
        return [r["day"] for r in rows]

    async def get_guild_key(self, guild_id: int) -> Optional[bytes]:
        async with self._pool.acquire() as conn:
            value = await conn.fetchval(
                "SELECT wrapped FROM message_vault_guild_keys WHERE guild_id = $1", guild_id)
        return bytes(value) if value is not None else None

    async def create_guild_key(self, guild_id: int, wrapped: bytes) -> bytes:
        async with self._pool.acquire() as conn:
            value = await conn.fetchval("""
                WITH ins AS (
                    INSERT INTO message_vault_guild_keys (guild_id, wrapped) VALUES ($1, $2)
                    ON CONFLICT (guild_id) DO NOTHING RETURNING wrapped)
                SELECT wrapped FROM ins
                UNION ALL SELECT wrapped FROM message_vault_guild_keys WHERE guild_id = $1
                LIMIT 1
            """, guild_id, wrapped)
        return bytes(value)

    async def get_user_key(self, pseudonym: bytes) -> Optional[bytes]:
        async with self._pool.acquire() as conn:
            value = await conn.fetchval(
                "SELECT wrapped FROM message_vault_user_keys WHERE user_pseudo = $1", pseudonym)
        return bytes(value) if value is not None else None

    async def create_user_key(self, pseudonym: bytes, wrapped: bytes) -> bytes:
        async with self._pool.acquire() as conn:
            value = await conn.fetchval("""
                WITH ins AS (
                    INSERT INTO message_vault_user_keys (user_pseudo, wrapped) VALUES ($1, $2)
                    ON CONFLICT (user_pseudo) DO NOTHING RETURNING wrapped)
                SELECT wrapped FROM ins
                UNION ALL SELECT wrapped FROM message_vault_user_keys WHERE user_pseudo = $1
                LIMIT 1
            """, pseudonym, wrapped)
        return bytes(value)

    # ------------------------------------------------------------------ #
    # Pair keys (user x server)
    # ------------------------------------------------------------------ #

    async def get_pair_key(self, guild_id: int, pseudonym: bytes) -> Optional[Tuple[bytes, bytes]]:
        """``(key_id, wrapped)`` of a (server, user) pair."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT key_id, wrapped FROM message_vault_pair_keys
                WHERE guild_id = $1 AND user_pseudo = $2
            """, guild_id, pseudonym)
        return (bytes(row["key_id"]), bytes(row["wrapped"])) if row else None

    async def create_pair_key(self, guild_id: int, pseudonym: bytes, key_id: bytes,
                              wrapped: bytes) -> Tuple[bytes, bytes]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("""
                WITH ins AS (
                    INSERT INTO message_vault_pair_keys (key_id, guild_id, user_pseudo, wrapped)
                    VALUES ($1, $2, $3, $4)
                    ON CONFLICT (guild_id, user_pseudo) DO NOTHING
                    RETURNING key_id, wrapped)
                SELECT key_id, wrapped FROM ins
                UNION ALL
                SELECT key_id, wrapped FROM message_vault_pair_keys
                WHERE guild_id = $2 AND user_pseudo = $3
                LIMIT 1
            """, key_id, guild_id, pseudonym, wrapped)
        return bytes(row["key_id"]), bytes(row["wrapped"])

    async def get_pair_by_key_id(self, key_id: bytes) -> Optional[Tuple[int, bytes, bytes]]:
        """``(guild_id, user_pseudo, wrapped)`` behind a record's key id."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT guild_id, user_pseudo, wrapped FROM message_vault_pair_keys
                WHERE key_id = $1
            """, key_id)
        if row is None:
            return None
        return int(row["guild_id"]), bytes(row["user_pseudo"]), bytes(row["wrapped"])

    # ------------------------------------------------------------------ #
    # Erasure (one transaction)
    # ------------------------------------------------------------------ #

    async def erase_keys(self, *, guild_id: Optional[int], pseudonym: Optional[bytes],
                         source: str, requested_by: Optional[int] = None) -> Dict[str, int]:
        """Delete the keys of a scope and file the erasure in the audit table.

        * server only       -> the server key + every pair of that server;
        * user only         -> the user key + every pair of that user;
        * server and user   -> that one pair.
        """
        if guild_id is None and pseudonym is None:
            raise ValueError("an erasure needs a server, a user or both")
        counts = {"guild": 0, "user": 0, "pairs": 0}
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                if guild_id is not None and pseudonym is not None:
                    status = await conn.execute("""
                        DELETE FROM message_vault_pair_keys
                        WHERE guild_id = $1 AND user_pseudo = $2
                    """, guild_id, pseudonym)
                    counts["pairs"] = _count(status)
                    scope = "member"
                elif guild_id is not None:
                    counts["guild"] = _count(await conn.execute(
                        "DELETE FROM message_vault_guild_keys WHERE guild_id = $1", guild_id))
                    counts["pairs"] = _count(await conn.execute(
                        "DELETE FROM message_vault_pair_keys WHERE guild_id = $1", guild_id))
                    scope = "guild"
                else:
                    counts["user"] = _count(await conn.execute(
                        "DELETE FROM message_vault_user_keys WHERE user_pseudo = $1", pseudonym))
                    counts["pairs"] = _count(await conn.execute(
                        "DELETE FROM message_vault_pair_keys WHERE user_pseudo = $1", pseudonym))
                    scope = "user"
                await conn.execute("""
                    INSERT INTO message_vault_erasures
                        (scope, guild_id, user_pseudo, source, requested_by)
                    VALUES ($1, $2, $3, $4, $5)
                """, scope, guild_id, pseudonym, source, requested_by)
        return counts

    # ------------------------------------------------------------------ #
    # Blocks (no collection at all)
    # ------------------------------------------------------------------ #

    async def add_vault_block(self, guild_id: int, pseudonym: bytes) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO message_vault_blocks (guild_id, user_pseudo) VALUES ($1, $2)
                ON CONFLICT DO NOTHING
            """, guild_id, pseudonym)

    async def remove_vault_block(self, guild_id: int, pseudonym: bytes) -> bool:
        async with self._pool.acquire() as conn:
            status = await conn.execute("""
                DELETE FROM message_vault_blocks WHERE guild_id = $1 AND user_pseudo = $2
            """, guild_id, pseudonym)
        return _count(status) > 0

    async def list_vault_blocks(self) -> List[Tuple[int, bytes]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("SELECT guild_id, user_pseudo FROM message_vault_blocks")
        return [(int(r["guild_id"]), bytes(r["user_pseudo"])) for r in rows]

    # ------------------------------------------------------------------ #
    # Storage channels
    # ------------------------------------------------------------------ #

    async def get_vault_channel(self, day: date, shard: int) -> Optional[dict]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT day, shard, channel_id, webhook_id, webhook_token
                FROM message_vault_channels WHERE day = $1 AND shard = $2
            """, day, shard)
        return dict(row) if row else None

    async def save_vault_channel(self, day: date, shard: int, channel_id: int,
                                 webhook_id: int, webhook_token: bytes) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO message_vault_channels (day, shard, channel_id, webhook_id, webhook_token)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (day, shard) DO UPDATE SET
                    channel_id = EXCLUDED.channel_id,
                    webhook_id = EXCLUDED.webhook_id,
                    webhook_token = EXCLUDED.webhook_token
            """, day, shard, channel_id, webhook_id, webhook_token)

    async def list_vault_channels(self) -> List[dict]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT day, shard, channel_id FROM message_vault_channels ORDER BY day, shard
            """)
        return [dict(r) for r in rows]

    async def delete_vault_channel(self, day: date, shard: int) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM message_vault_channels WHERE day = $1 AND shard = $2", day, shard)

    # ------------------------------------------------------------------ #
    # Status
    # ------------------------------------------------------------------ #

    async def vault_counts(self) -> Dict[str, int]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT
                    (SELECT count(*) FROM message_vault_day_keys)   AS days,
                    (SELECT count(*) FROM message_vault_guild_keys) AS guilds,
                    (SELECT count(*) FROM message_vault_user_keys)  AS users,
                    (SELECT count(*) FROM message_vault_pair_keys)  AS pairs,
                    (SELECT count(*) FROM message_vault_blocks)     AS blocks,
                    (SELECT count(*) FROM message_vault_erasures)   AS erasures
            """)
        return {k: int(v) for k, v in dict(row).items()}


def _count(status: str) -> int:
    """Row count out of an asyncpg command tag (``"DELETE 3"``)."""
    try:
        return int(str(status).rsplit(" ", 1)[-1])
    except (ValueError, IndexError):
        return 0
