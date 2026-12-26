"""Transfers from Manage to Moddy (``manage_migrations``).

One row per transfer of a server; a finished transfer is reopened to move what
was left, a cancelled one is never touched again. ``runner`` + ``heartbeat_at``
are a lease, so a restart (or two overlapping deployments) never runs the same
transfer twice. See docs/features/MANAGE_MIGRATION.md.
"""

from __future__ import annotations

import json
import uuid
from typing import Any, Dict, List, Optional

import asyncpg

#: States a transfer is running in (the partial unique index uses the same list).
RUNNING = ("pending", "exporting", "importing")
_RUNNING_SQL = "('pending', 'exporting', 'importing')"

_JSON = ("modules", "report", "previous", "choices")
_WRITABLE = _JSON + ("state", "step", "origin", "actor_id", "export_origin", "error",
                     "attempts", "runner")


def _row(record) -> Optional[Dict[str, Any]]:
    if record is None:
        return None
    row = dict(record)
    row["id"] = str(row["id"])
    for key in _JSON:
        value = row.get(key)
        row[key] = json.loads(value) if isinstance(value, str) else (value or {})
    return row


class ManageMigrationRepository:
    """``bot.db.manage_migrations``."""

    def __init__(self, db):
        self.db = db

    @property
    def pool(self):
        return self.db.pool

    async def _fetch(self, sql: str, *args) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            return [_row(r) for r in await conn.fetch(sql, *args)]

    async def _one(self, sql: str, *args) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(sql, *args))

    async def create(self, guild_id: int, origin: str, actor_id: Optional[int],
                     runner: str) -> Optional[Dict[str, Any]]:
        """A new pending transfer. None: one is already running for this server."""
        return await self._one(f"""
            INSERT INTO manage_migrations (id, guild_id, state, origin, actor_id, runner,
                                           heartbeat_at)
            VALUES ($1, $2, 'pending', $3, $4, $5, now())
            ON CONFLICT (guild_id) WHERE state IN {_RUNNING_SQL} DO NOTHING
            RETURNING *
        """, uuid.uuid4(), guild_id, origin, actor_id, runner)

    async def reopen(self, transfer_id: str, origin: str, actor_id: Optional[int],
                     runner: str) -> Optional[Dict[str, Any]]:
        """Run a finished transfer again. None: it (or another one) is running."""
        try:
            return await self._one(f"""
                UPDATE manage_migrations
                SET state = 'pending', origin = $2, actor_id = COALESCE($3, actor_id),
                    runner = $4, heartbeat_at = now(), updated_at = now(), finished_at = NULL,
                    error = NULL, attempts = 0
                WHERE id = $1 AND state NOT IN {_RUNNING_SQL} AND state <> 'cancelled'
                RETURNING *
            """, uuid.UUID(transfer_id), origin, actor_id, runner)
        except asyncpg.UniqueViolationError:
            return None

    async def update(self, transfer_id: str, *, finished: bool = False,
                     **fields: Any) -> Optional[Dict[str, Any]]:
        unknown = set(fields) - set(_WRITABLE)
        if unknown:
            raise ValueError(f"unknown columns: {sorted(unknown)}")
        sets, values = ["updated_at = now()", "heartbeat_at = now()"], [uuid.UUID(transfer_id)]
        for name, value in fields.items():
            values.append(json.dumps(value) if name in _JSON else value)
            sets.append(f"{name} = ${len(values)}" + ("::jsonb" if name in _JSON else ""))
        if finished:
            sets.append("finished_at = now()")
        return await self._one(
            f"UPDATE manage_migrations SET {', '.join(sets)} WHERE id = $1 RETURNING *", *values)

    async def heartbeat(self, transfer_id: str) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("UPDATE manage_migrations SET heartbeat_at = now() WHERE id = $1",
                               uuid.UUID(transfer_id))

    async def latest(self, guild_id: int) -> Optional[Dict[str, Any]]:
        return await self._one("SELECT * FROM manage_migrations WHERE guild_id = $1 "
                               "ORDER BY created_at DESC LIMIT 1", guild_id)

    async def latest_many(self, guild_ids: List[int]) -> Dict[int, Dict[str, Any]]:
        rows = await self._fetch(
            "SELECT DISTINCT ON (guild_id) * FROM manage_migrations "
            "WHERE guild_id = ANY($1::bigint[]) ORDER BY guild_id, created_at DESC", guild_ids)
        return {row["guild_id"]: row for row in rows}

    async def claim_stale(self, runner: str, stale_seconds: int = 120) -> List[Dict[str, Any]]:
        """Take over the transfers nobody renews any more (a restart cut them)."""
        return await self._fetch(f"""
            UPDATE manage_migrations SET runner = $1, heartbeat_at = now(),
                                         attempts = attempts + 1
            WHERE state IN {_RUNNING_SQL}
              AND (heartbeat_at IS NULL OR heartbeat_at < now() - make_interval(secs => $2))
            RETURNING *
        """, runner, float(stale_seconds))

    async def stamp(self, transfer_id: str, now_ms: int) -> Optional[int]:
        """The next ``updatedAt`` sent to Manage (only ever grows); marks unsynced."""
        async with self.pool.acquire() as conn:
            return await conn.fetchval(
                "UPDATE manage_migrations SET push_stamp = GREATEST($2::bigint, push_stamp + 1), "
                "synced = FALSE WHERE id = $1 RETURNING push_stamp",
                uuid.UUID(transfer_id), now_ms)

    async def mark_synced(self, transfer_id: str, stamp: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("UPDATE manage_migrations SET synced = TRUE "
                               "WHERE id = $1 AND push_stamp = $2", uuid.UUID(transfer_id), stamp)

    async def unsynced(self, limit: int = 50) -> List[Dict[str, Any]]:
        """Latest transfer of a server whose state Manage has not acknowledged."""
        return await self._fetch("""
            SELECT * FROM manage_migrations m WHERE NOT synced
              AND NOT EXISTS (SELECT 1 FROM manage_migrations n
                              WHERE n.guild_id = m.guild_id AND n.created_at > m.created_at)
            ORDER BY updated_at LIMIT $1
        """, limit)

    async def with_later(self) -> List[Dict[str, Any]]:
        return await self._fetch("""
            SELECT * FROM manage_migrations m WHERE state = 'done'
              AND EXISTS (SELECT 1 FROM jsonb_each_text(m.modules) e WHERE e.value = 'later')
              AND NOT EXISTS (SELECT 1 FROM manage_migrations n
                              WHERE n.guild_id = m.guild_id AND n.created_at > m.created_at)
        """)

    async def unreachable(self, max_attempts: int) -> List[Dict[str, Any]]:
        """Automatic transfers Manage did not answer to: to try again."""
        return await self._fetch("""
            SELECT * FROM manage_migrations m WHERE state = 'failed' AND origin = 'auto'
              AND error = 'manage_unreachable' AND attempts < $1
              AND NOT EXISTS (SELECT 1 FROM manage_migrations n
                              WHERE n.guild_id = m.guild_id AND n.created_at > m.created_at)
        """, max_attempts)

    async def delete(self, transfer_id: str) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("DELETE FROM manage_migrations WHERE id = $1",
                               uuid.UUID(transfer_id))
