"""Personal data of one user (``bot.db.privacy``): read it all, erase it.

The tables, columns and statements come from ``core/privacy/registry.py``
(constants); the user's id is the only parameter. See docs/features/PRIVACY.md.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

from core.privacy import registry
from core.privacy.export import own_messages

logger = logging.getLogger("moddy.database.privacy")

#: Transcripts opened for one export: each is decompressed one at a time.
TRANSCRIPT_LIMIT = 500


def _decode(row) -> Dict[str, Any]:
    """A row as a dict, its JSONB columns parsed (asyncpg gives them as text)."""
    out = dict(row)
    for key in ("attributes", "data", "variables", "details", "payload", "request", "utm",
                "params", "roles", "denied_commands", "role_permissions", "attachments",
                "embeds", "sections"):
        if isinstance(out.get(key), str):
            try:
                out[key] = json.loads(out[key])
            except ValueError:
                pass
    return out


class PrivacyRepository:
    """``bot.db.privacy``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    async def collect(self, user_id: int) -> Tuple[Dict[str, List[Dict[str, Any]]], List[str]]:
        """``({list name: rows}, [names of the lists that were cut])``.

        A table that cannot be read fails the whole export: a copy with a
        silent hole would be a wrong answer to a right of access.
        """
        data: Dict[str, List[Dict[str, Any]]] = {}
        truncated: List[str] = []
        limit = registry.EXPORT_ROW_LIMIT
        async with self._pool.acquire() as conn:
            for source in registry.SOURCES:
                rows = await conn.fetch(
                    f"SELECT {', '.join(source.columns)} FROM {source.table} "
                    f"WHERE {source.where} LIMIT {limit + 1}", user_id)
                if len(rows) > limit:
                    truncated.append(source.key)
                data[source.key] = [_decode(r) for r in rows[:limit]]
            await self._add_wording(conn, data["notifications"])
        transcripts, cut = await self._transcripts(user_id)
        data["ticket_messages"] = transcripts
        if cut:
            truncated.append("ticket_messages")
        return data, truncated

    @staticmethod
    async def _add_wording(conn, notifications: List[Dict[str, Any]]) -> None:
        """Put the text of each private message next to its values."""
        hashes = list({n["content_hash"] for n in notifications})
        rows = await conn.fetch(
            "SELECT hash, payload FROM notification_contents WHERE hash = ANY($1::text[])",
            hashes) if hashes else []
        bodies = {r["hash"]: _decode(r)["payload"] for r in rows}
        for notification in notifications:
            body = bodies.get(notification.pop("content_hash"))
            body = body if isinstance(body, dict) else {}
            notification["title"] = body.get("title")
            notification["body"] = body.get("body")

    async def _transcripts(self, user_id: int) -> Tuple[List[Dict[str, Any]], bool]:
        from utils.compression import decompress

        async with self._pool.acquire() as conn:
            ids = [r["transcript_id"] for r in await conn.fetch(
                "SELECT transcript_id FROM ticket_transcript_authors WHERE author_id = $1 "
                "ORDER BY transcript_id DESC LIMIT $2", user_id, TRANSCRIPT_LIMIT + 1)]
        out: List[Dict[str, Any]] = []

        def _own(payload: bytes, codec: str) -> List[Dict[str, Any]]:
            return own_messages(json.loads(decompress(payload, codec)), user_id)

        for transcript_id in ids[:TRANSCRIPT_LIMIT]:
            async with self._pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT guild_id, ticket_number, opened_at, closed_at, codec, payload "
                    "FROM ticket_transcripts WHERE id = $1", transcript_id)
            if row is None:
                continue
            messages = await asyncio.to_thread(_own, bytes(row["payload"]), row["codec"])
            out.append({"guild_id": row["guild_id"], "ticket_number": row["ticket_number"],
                        "opened_at": row["opened_at"], "closed_at": row["closed_at"],
                        "messages": messages})
        return out, len(ids) > TRANSCRIPT_LIMIT

    async def erase(self, user_id: int, categories: Sequence[str]) -> None:
        """Erase these categories (``registry.ERASURES``), all or nothing."""
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                for category in categories:
                    for statement in registry.ERASURES[category]:
                        await conn.execute(statement, user_id)

    async def support_cards(self, user_id: int) -> List[Tuple[int, int]]:
        """``(channel, message)`` of the team's cards an erasure makes stale."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT channel_id, message_id FROM support_requests
                WHERE user_id = $1 AND status = 'resolved'
                  AND channel_id IS NOT NULL AND message_id IS NOT NULL
            """, user_id)
        return [(r["channel_id"], r["message_id"]) for r in rows]

    async def erased_since(self, user_id: int, category: str, hours: int) -> bool:
        """Whether ``category`` was already erased in the last ``hours``."""
        async with self._pool.acquire() as conn:
            return bool(await conn.fetchval("""
                SELECT EXISTS (
                    SELECT 1 FROM action_runs
                    WHERE actor_id = $1 AND action_id = 'privacy.erase' AND status = 'ok'
                      AND created_at > now() - make_interval(hours => $3::int)
                      AND result->'done'->'erased' ? $2::text)
            """, user_id, category, hours))

    # -- Erasures not finished yet (``privacy_erasures``) -------------------- #

    async def open_erasure(self, user_id: int, parts: Sequence[str], locale: str,
                           staff_id: Optional[int] = None) -> Dict[str, Any]:
        """Write the request down, with what an earlier one still has to do.

        ``staff_id``: who handled it for the person, ``None`` with ``/privacy``."""
        async with self._pool.acquire() as conn:
            return dict(await conn.fetchrow("""
                INSERT INTO privacy_erasures (user_id, reference, parts, locale, staff_id)
                VALUES ($1, gen_random_uuid(), $2::text[], $3, $4)
                ON CONFLICT (user_id) DO UPDATE
                    SET reference = EXCLUDED.reference,
                        parts = ARRAY(SELECT DISTINCT unnest(
                            privacy_erasures.parts || EXCLUDED.parts)),
                        locale = EXCLUDED.locale, staff_id = EXCLUDED.staff_id,
                        attempts = 0, requested_at = now(),
                        updated_at = now()
                RETURNING user_id, reference, parts, locale, staff_id, attempts, requested_at,
                          done, copy
            """, user_id, list(parts), locale, staff_id))

    async def save_erasure(self, user_id: int, left: Sequence[str], done: Sequence[str],
                           copy: Optional[bytes]) -> None:
        """What is left to do, what is done, and the copy the person has not got yet."""
        async with self._pool.acquire() as conn:
            await conn.execute(
                "UPDATE privacy_erasures SET parts = $2::text[], done = $3::text[], copy = $4, "
                "attempts = attempts + 1, updated_at = now() WHERE user_id = $1",
                user_id, list(left), list(done), copy)

    async def close_erasure(self, user_id: int) -> None:
        """Forget a finished request, the copy with it."""
        async with self._pool.acquire() as conn:
            await conn.execute("DELETE FROM privacy_erasures WHERE user_id = $1", user_id)

    async def unfinished_erasures(self, idle_minutes: int, limit: int) -> List[Dict[str, Any]]:
        """Oldest attempt first; ``idle_minutes`` leaves alone the ones running now.
        With nothing left to erase, only the message is missing: every 12 hours."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT user_id, reference, parts, locale, staff_id, attempts, requested_at,
                       done, copy
                FROM privacy_erasures
                WHERE updated_at < now() - CASE WHEN cardinality(parts) = 0
                    THEN interval '12 hours' ELSE make_interval(mins => $1::int) END
                ORDER BY updated_at LIMIT $2
            """, idle_minutes, limit)
        return [dict(r) for r in rows]
