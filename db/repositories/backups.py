"""Server backups (``guild_backups``), as ``bot.db.backups``.

* ``guild_backups``: one row per backup, the snapshot as versioned JSONB.
* ``guild_backup_assets``: its pictures (icon, emojis, stickers…), which must
  survive the server deleting them. Loaded one by one.
* ``guild_backup_jobs``: one row per restoration. The heartbeat (``updated_at``)
  is how a restoration cut by a restart is found and reported.

See docs/features/SERVER_BACKUPS.md.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping, Optional

MANUAL, AUTO = "manual", "auto"

#: Everything but the snapshot, which can weigh several MB.
_COLUMNS = ("id, code, guild_id, guild_name, name, author_id, kind, elements, version, "
            "counts, size_bytes, created_at")
_JOB_COLUMNS = ("id, guild_id, actor_id, source_ref, safety_id, status, step, done, total, "
                "report, locale, created_at, updated_at, finished_at")


def _loads(value: Any) -> Any:
    return json.loads(value) if isinstance(value, str) else value


def _backup(row) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    out = dict(row)
    out["id"], out["elements"] = str(out["id"]), list(out["elements"])
    for key in ("counts", "snapshot"):
        if key in out:
            out[key] = _loads(out[key])
    return out


def _job(row) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    out = dict(row)
    out["id"], out["report"] = str(out["id"]), _loads(out["report"]) or {}
    out["safety_id"] = str(out["safety_id"]) if out["safety_id"] else None
    return out


class BackupsRepository:
    """``bot.db.backups``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    # -- backups --------------------------------------------------------- #

    async def create(self, *, code: str, guild_id: int, guild_name: str, name: str, author_id: int,
                     kind: str, elements: List[str], version: int, snapshot: Mapping[str, Any],
                     counts: Mapping[str, int], assets: Mapping[str, bytes],
                     limit: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Store a backup and its pictures. None when the server is at ``limit``
        (counted under a lock: two creations cannot both take the last place)."""
        body = json.dumps(snapshot, ensure_ascii=False)
        size = len(body.encode()) + sum(map(len, assets.values()))
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext('guild_backups'), $1)",
                                   guild_id % 2_147_483_647)
                if limit is not None and await conn.fetchval(
                        "SELECT count(*) FROM guild_backups WHERE guild_id = $1 AND kind = $2",
                        guild_id, MANUAL) >= limit:
                    return None
                row = await conn.fetchrow(f"""
                    INSERT INTO guild_backups (code, guild_id, guild_name, name, author_id, kind,
                                               elements, version, snapshot, counts, size_bytes)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10::jsonb, $11)
                    RETURNING {_COLUMNS}
                """, code, guild_id, guild_name, name, author_id, kind, list(elements), version,
                    body, json.dumps(counts), size)
                if assets:
                    await conn.executemany(
                        "INSERT INTO guild_backup_assets (backup_id, key, data) VALUES ($1, $2, $3)",
                        [(row["id"], key, data) for key, data in assets.items()])
        return _backup(row)

    async def get(self, backup_id: str) -> Optional[Dict[str, Any]]:
        """One backup, snapshot included."""
        async with self._pool.acquire() as conn:
            return _backup(await conn.fetchrow(
                f"SELECT {_COLUMNS}, snapshot FROM guild_backups WHERE id = $1::uuid", backup_id))

    async def by_code(self, code: str) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            return _backup(await conn.fetchrow(
                f"SELECT {_COLUMNS}, snapshot FROM guild_backups WHERE code = $1", code))

    async def list(self, guild_id: int) -> List[Dict[str, Any]]:
        """The backups of a server, newest first, without their snapshot."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                f"SELECT {_COLUMNS} FROM guild_backups WHERE guild_id = $1 "
                "ORDER BY created_at DESC", guild_id)
        return [_backup(row) for row in rows]

    async def count(self, guild_id: int) -> int:
        async with self._pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT count(*) FROM guild_backups WHERE guild_id = $1 AND kind = $2",
                guild_id, MANUAL)

    async def delete(self, backup_id: str, guild_id: int) -> Optional[Dict[str, Any]]:
        """Only the server a backup comes from can delete it."""
        async with self._pool.acquire() as conn:
            return _backup(await conn.fetchrow(
                "DELETE FROM guild_backups WHERE id = $1::uuid AND guild_id = $2 "
                f"RETURNING {_COLUMNS}", backup_id, guild_id))

    async def drop_old_auto(self, guild_id: int, keep: List[str]) -> None:
        """One safety backup per server: the newest replaces the others."""
        async with self._pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM guild_backups WHERE guild_id = $1 AND kind = $2 "
                "AND NOT (id = ANY($3::uuid[]))", guild_id, AUTO, keep)

    async def asset(self, backup_id: str, key: str) -> Optional[bytes]:
        async with self._pool.acquire() as conn:
            data = await conn.fetchval(
                "SELECT data FROM guild_backup_assets WHERE backup_id = $1::uuid AND key = $2",
                backup_id, key)
        return bytes(data) if data is not None else None

    # -- restorations ---------------------------------------------------- #

    async def start_job(self, *, guild_id: int, actor_id: int, source_ref: str, total: int,
                        locale: str) -> Optional[Dict[str, Any]]:
        """None when a restoration is already running on this server."""
        async with self._pool.acquire() as conn:
            return _job(await conn.fetchrow(f"""
                INSERT INTO guild_backup_jobs (guild_id, actor_id, source_ref, total, locale)
                VALUES ($1, $2, $3, $4, $5)
                ON CONFLICT (guild_id) WHERE status = 'running' DO NOTHING
                RETURNING {_JOB_COLUMNS}
            """, guild_id, actor_id, source_ref, total, locale))

    async def beat(self, job_id: str, *, step: str, done: int, report: Mapping[str, Any],
                   safety_id: Optional[str] = None) -> None:
        """Progress + proof of life."""
        async with self._pool.acquire() as conn:
            await conn.execute("""
                UPDATE guild_backup_jobs
                SET step = $2, done = $3, report = $4::jsonb,
                    safety_id = COALESCE($5::uuid, safety_id), updated_at = now()
                WHERE id = $1::uuid AND status = 'running'
            """, job_id, step, done, json.dumps(report), safety_id)

    async def finish_job(self, job_id: str, status: str, *, done: int,
                         report: Mapping[str, Any]) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("""
                UPDATE guild_backup_jobs
                SET status = $2, done = $3, report = $4::jsonb, updated_at = now(),
                    finished_at = now()
                WHERE id = $1::uuid AND status = 'running'
            """, job_id, status, done, json.dumps(report))

    async def claim_interrupted(self, stale_seconds: int) -> List[Dict[str, Any]]:
        """Restorations whose process died: marked, and returned once."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(f"""
                UPDATE guild_backup_jobs SET status = 'interrupted', finished_at = now()
                WHERE status = 'running' AND updated_at < now() - make_interval(secs => $1)
                RETURNING {_JOB_COLUMNS}
            """, float(stale_seconds))
        return [_job(row) for row in rows]
