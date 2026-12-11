"""Shades memory notes (PLAN §9.2, P2-06): ``shade_memories`` + ``shade_memory_scopes``.

Exposed as ``bot.db.memories`` (a namespace, like ``bot.db.shades``). Reads
and writes only; every decision (validation, scopes, confidentiality) lives
in ``shades/memory/``. Embeddings are float32 bytes, the automod precedents'
format (``db/repositories/precedents.py``): no pgvector. Every query is
parameterised; deletions go in bounded batches.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence

from db.repositories.precedents import pack_vector, unpack_vector

logger = logging.getLogger("moddy.database.shade_memories")

MAX_DELETE_BATCH = 5000

#: Columns read for display / export (never the embedding).
_COLUMNS = ("id, level, subject_type, subject_id, category, key, value, confidence, "
            "guild_id, channel_id, shade_id, message_id, public_channel, visibility, "
            "author_id, source, created_at, updated_at, expires_at")


def _row(record, *, vector: bool = False) -> Dict[str, Any]:
    data = dict(record)
    if vector:
        data["embedding"] = unpack_vector(data.get("embedding"))
    else:
        data.pop("embedding", None)
    return data


class ShadeMemoriesRepository:
    """``bot.db.memories``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    # ------------------------------------------------------------------ #
    # Writes
    # ------------------------------------------------------------------ #

    async def upsert(self, *, id: str, level: str, subject_type: str, subject_id: int,
                     category: str, key: str, value: str, confidence: float, guild_id: int,
                     channel_id: Optional[int], shade_id: str, message_id: Optional[int],
                     public_channel: bool, visibility: str, author_id: Optional[int],
                     source: str, expires_at: Optional[datetime]) -> Dict[str, Any]:
        """Insert, or update the note with the same (level, subject, guild, key).

        Returns the row plus ``inserted`` (False = an existing note was updated;
        its embedding is cleared, the value changed).
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(f"""
                INSERT INTO shade_memories (
                    id, level, subject_type, subject_id, category, key, value, confidence,
                    guild_id, channel_id, shade_id, message_id, public_channel, visibility,
                    author_id, source, expires_at
                ) VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14,
                          $15, $16, $17)
                ON CONFLICT (level, subject_type, subject_id, guild_id, key) DO UPDATE SET
                    category = EXCLUDED.category, value = EXCLUDED.value,
                    confidence = EXCLUDED.confidence, channel_id = EXCLUDED.channel_id,
                    shade_id = EXCLUDED.shade_id, message_id = EXCLUDED.message_id,
                    public_channel = EXCLUDED.public_channel,
                    visibility = EXCLUDED.visibility, author_id = EXCLUDED.author_id,
                    source = EXCLUDED.source, expires_at = EXCLUDED.expires_at,
                    embedding = NULL, updated_at = now()
                RETURNING {_COLUMNS}, (xmax = 0) AS inserted
            """, id, level, subject_type, subject_id, category, key, value, confidence,
                guild_id, channel_id, shade_id, message_id, public_channel, visibility,
                author_id, source, expires_at)
        return dict(row)

    async def set_embedding(self, note_id: str, vector: Sequence[float]) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("UPDATE shade_memories SET embedding = $2 WHERE id = $1",
                               note_id, pack_vector(vector) if vector else None)

    async def count_subject(self, level: str, subject_type: str, subject_id: int,
                            guild_id: int) -> int:
        async with self._pool.acquire() as conn:
            return int(await conn.fetchval("""
                SELECT count(*) FROM shade_memories
                WHERE level = $1 AND subject_type = $2 AND subject_id = $3 AND guild_id = $4
            """, level, subject_type, subject_id, guild_id) or 0)

    async def has_key(self, level: str, subject_type: str, subject_id: int, guild_id: int,
                      key: str) -> bool:
        async with self._pool.acquire() as conn:
            return bool(await conn.fetchval("""
                SELECT 1 FROM shade_memories WHERE level = $1 AND subject_type = $2
                AND subject_id = $3 AND guild_id = $4 AND key = $5
            """, level, subject_type, subject_id, guild_id, key))

    # ------------------------------------------------------------------ #
    # Turn recall (one bounded query)
    # ------------------------------------------------------------------ #

    async def candidates(self, *, user_id: int, guild_id: int, channel_ids: Iterable[int],
                         limit: int = 200) -> List[Dict[str, Any]]:
        """The requester's own notes (every server) + this server's and channel's
        notes, newest first, with embeddings and the member's current scope."""
        channels = sorted({int(c) for c in channel_ids if c})
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT {", ".join("m." + c.strip() for c in _COLUMNS.split(","))},
                       m.embedding, s.scope AS member_scope
                FROM shade_memories m
                LEFT JOIN shade_memory_scopes s
                       ON m.level = 'member' AND s.user_id = m.subject_id
                WHERE (m.expires_at IS NULL OR m.expires_at > now()) AND (
                      (m.level = 'member' AND m.subject_type = 'user' AND m.subject_id = $1)
                   OR (m.level = 'guild' AND m.guild_id = $2 AND m.subject_id = $2)
                   OR (m.level = 'channel' AND m.guild_id = $2
                       AND m.subject_id = ANY($3::bigint[])))
                ORDER BY m.updated_at DESC
                LIMIT $4
            """, user_id, guild_id, channels, limit)
        return [_row(r, vector=True) for r in rows]

    # ------------------------------------------------------------------ #
    # A member's own notes (/shades memory, export, erasure)
    # ------------------------------------------------------------------ #

    async def for_user(self, user_id: int, *, guild_id: Optional[int] = None,
                       limit: int = 10, offset: int = 0) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT {_COLUMNS} FROM shade_memories
                WHERE level = 'member' AND subject_type = 'user' AND subject_id = $1
                  AND ($2::bigint IS NULL OR guild_id = $2)
                ORDER BY updated_at DESC, id LIMIT $3 OFFSET $4
            """, user_id, guild_id, limit, offset)
        return [_row(r) for r in rows]

    async def count_for_user(self, user_id: int, *, guild_id: Optional[int] = None) -> int:
        async with self._pool.acquire() as conn:
            return int(await conn.fetchval("""
                SELECT count(*) FROM shade_memories
                WHERE level = 'member' AND subject_type = 'user' AND subject_id = $1
                  AND ($2::bigint IS NULL OR guild_id = $2)
            """, user_id, guild_id) or 0)

    async def delete_user_note(self, note_id: str, user_id: int) -> bool:
        """Delete one note **about** ``user_id`` (never someone else's)."""
        async with self._pool.acquire() as conn:
            done = await conn.execute("""
                DELETE FROM shade_memories WHERE id = $1 AND level = 'member'
                AND subject_type = 'user' AND subject_id = $2
            """, note_id, user_id)
        return done.endswith(" 1")

    async def delete_user_notes(self, user_id: int, *, guild_id: Optional[int] = None,
                                limit: int = MAX_DELETE_BATCH) -> int:
        async with self._pool.acquire() as conn:
            done = await conn.execute("""
                DELETE FROM shade_memories WHERE id IN (
                    SELECT id FROM shade_memories WHERE level = 'member'
                    AND subject_type = 'user' AND subject_id = $1
                    AND ($2::bigint IS NULL OR guild_id = $2) LIMIT $3)
            """, user_id, guild_id, min(limit, MAX_DELETE_BATCH))
        return int(done.split()[-1])

    async def delete_shade_notes(self, shade_id: str, *, limit: int = MAX_DELETE_BATCH) -> int:
        """Every note taken by ``shade_id`` (a deleted shade, PLAN §9.4). Bounded batch."""
        async with self._pool.acquire() as conn:
            done = await conn.execute("""
                DELETE FROM shade_memories WHERE id IN (
                    SELECT id FROM shade_memories WHERE shade_id = $1 LIMIT $2)
            """, shade_id, min(limit, MAX_DELETE_BATCH))
        return int(done.split()[-1])

    async def delete_key(self, *, level: str, subject_type: str, subject_id: int,
                         key: str, guild_id: Optional[int] = None) -> int:
        async with self._pool.acquire() as conn:
            done = await conn.execute("""
                DELETE FROM shade_memories WHERE level = $1 AND subject_type = $2
                AND subject_id = $3 AND key = $4 AND ($5::bigint IS NULL OR guild_id = $5)
            """, level, subject_type, subject_id, key, guild_id)
        return int(done.split()[-1])

    async def forget_author(self, user_id: int) -> int:
        """Erasure: server / channel notes keep their content, lose their author."""
        async with self._pool.acquire() as conn:
            done = await conn.execute(
                "UPDATE shade_memories SET author_id = NULL WHERE author_id = $1", user_id)
        return int(done.split()[-1])

    async def get_scope(self, user_id: int) -> Optional[str]:
        async with self._pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT scope FROM shade_memory_scopes WHERE user_id = $1", user_id)

    async def set_scope(self, user_id: int, scope: str) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("""
                INSERT INTO shade_memory_scopes (user_id, scope) VALUES ($1, $2)
                ON CONFLICT (user_id) DO UPDATE SET scope = EXCLUDED.scope, updated_at = now()
            """, user_id, scope)

    async def delete_scope(self, user_id: int) -> int:
        async with self._pool.acquire() as conn:
            done = await conn.execute(
                "DELETE FROM shade_memory_scopes WHERE user_id = $1", user_id)
        return int(done.split()[-1])

    # ------------------------------------------------------------------ #
    # Server side (/config purge)
    # ------------------------------------------------------------------ #

    async def guild_notes(self, guild_id: int, *, limit: int = 10) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT {_COLUMNS} FROM shade_memories
                WHERE guild_id = $1 AND level IN ('guild', 'channel')
                ORDER BY updated_at DESC, id LIMIT $2
            """, guild_id, limit)
        return [_row(r) for r in rows]

    async def count_guild(self, guild_id: int) -> Dict[str, int]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT level, count(*) AS n FROM shade_memories WHERE guild_id = $1
                GROUP BY level
            """, guild_id)
        return {r["level"]: int(r["n"]) for r in rows}

    async def delete_guild_note(self, note_id: str, guild_id: int) -> bool:
        async with self._pool.acquire() as conn:
            done = await conn.execute("""
                DELETE FROM shade_memories WHERE id = $1 AND guild_id = $2
                AND level IN ('guild', 'channel')
            """, note_id, guild_id)
        return done.endswith(" 1")

    async def purge_guild(self, guild_id: int, level: str,
                          limit: int = MAX_DELETE_BATCH) -> int:
        if level not in ("guild", "channel"):
            raise ValueError(f"cannot purge level {level!r}")
        async with self._pool.acquire() as conn:
            done = await conn.execute("""
                DELETE FROM shade_memories WHERE id IN (
                    SELECT id FROM shade_memories WHERE guild_id = $1 AND level = $2 LIMIT $3)
            """, guild_id, level, min(limit, MAX_DELETE_BATCH))
        return int(done.split()[-1])

    # ------------------------------------------------------------------ #
    # Expiry and consolidation
    # ------------------------------------------------------------------ #

    async def set_departed(self, user_id: int, guild_id: int, days: int) -> int:
        """The member left: their notes born here expire in ``days`` (sooner kept)."""
        until = datetime.now(timezone.utc) + timedelta(days=days)
        async with self._pool.acquire() as conn:
            done = await conn.execute("""
                UPDATE shade_memories SET expires_at = LEAST(COALESCE(expires_at, $3), $3)
                WHERE level = 'member' AND subject_type = 'user' AND subject_id = $1
                AND guild_id = $2
            """, user_id, guild_id, until)
        return int(done.split()[-1])

    async def set_returned(self, user_id: int, guild_id: int, days: int) -> int:
        """The member came back: the normal expiry again (from the last update)."""
        async with self._pool.acquire() as conn:
            done = await conn.execute("""
                UPDATE shade_memories SET expires_at = updated_at + make_interval(days => $3)
                WHERE level = 'member' AND subject_type = 'user' AND subject_id = $1
                AND guild_id = $2 AND expires_at > now()
            """, user_id, guild_id, days)
        return int(done.split()[-1])

    async def delete_expired(self, limit: int = MAX_DELETE_BATCH) -> int:
        async with self._pool.acquire() as conn:
            done = await conn.execute("""
                DELETE FROM shade_memories WHERE id IN (
                    SELECT id FROM shade_memories
                    WHERE expires_at IS NOT NULL AND expires_at <= now() LIMIT $1)
            """, min(limit, MAX_DELETE_BATCH))
        return int(done.split()[-1])

    async def missing_embeddings(self, limit: int = 50) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT id, key, value FROM shade_memories WHERE embedding IS NULL
                ORDER BY updated_at DESC LIMIT $1
            """, limit)
        return [dict(r) for r in rows]

    async def trim_over_cap(self, level: str, cap: int, limit: int = MAX_DELETE_BATCH) -> int:
        """Delete the oldest notes of any subject above ``cap`` in one server."""
        async with self._pool.acquire() as conn:
            done = await conn.execute("""
                DELETE FROM shade_memories WHERE id IN (
                    SELECT id FROM (
                        SELECT id, row_number() OVER (
                            PARTITION BY subject_type, subject_id, guild_id
                            ORDER BY updated_at DESC) AS rank
                        FROM shade_memories WHERE level = $1) ranked
                    WHERE rank > $2 LIMIT $3)
            """, level, cap, min(limit, MAX_DELETE_BATCH))
        return int(done.split()[-1])
