"""Personal data of one user (``bot.db.privacy``): read it all, erase a category.

The tables, columns and statements come from ``core/privacy/registry.py``
(constants); the user's id is the only parameter. See docs/features/PRIVACY.md.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, List, Sequence, Tuple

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
                "embeds"):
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

    async def erase(self, user_id: int, category: str) -> int:
        """Erase one category, all or nothing. Returns the number of rows touched."""
        total = 0
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                for statement in registry.ERASURES[category]:
                    status = await conn.execute(statement, user_id)
                    total += int(status.rsplit(" ", 1)[-1])
        return total

    async def support_cards(self, user_id: int) -> List[Tuple[int, int]]:
        """``(channel, message)`` of the team's cards the ``support`` erasure makes stale."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT channel_id, message_id FROM support_requests
                WHERE user_id = $1 AND status = 'resolved' AND kind <> 'privacy'
                  AND channel_id IS NOT NULL AND message_id IS NOT NULL
            """, user_id)
        return [(r["channel_id"], r["message_id"]) for r in rows]

    async def erased_since(self, user_id: int, categories: Sequence[str], hours: int) -> bool:
        """Whether one of ``categories`` was already erased in the last ``hours``."""
        async with self._pool.acquire() as conn:
            return bool(await conn.fetchval("""
                SELECT EXISTS (
                    SELECT 1 FROM action_runs
                    WHERE actor_id = $1 AND action_id = 'privacy.erase' AND status = 'ok'
                      AND created_at > now() - make_interval(hours => $3::int)
                      AND result->'done'->'erased' ?| $2::text[])
            """, user_id, list(categories), hours))
