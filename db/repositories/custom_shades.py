"""Custom shades (PLAN §2, §7 bis, §13, P2-09): ``shades``, ``shade_deployments``,
``shade_guild_rules``.

Exposed as ``bot.db.custom_shades`` (a namespace, like ``bot.db.shades``).
Reads and writes only: who may do what (owner, Manage Server, premium), the
sheet check and the identity changes live in ``shades/custom/`` and
``shades/incarnation.py``. Every query is parameterised. Avatar bytes are only
read by the methods that need them (``with_avatar=True``,
``previous_avatar``): listings never load images.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple

logger = logging.getLogger("moddy.database.custom_shades")

#: Rule versions kept per server (older ones are pruned on each save).
RULE_VERSIONS_KEPT = 20

IDENTITY_STATUSES = ("pending", "ok", "failed", "rate_limited", "no_access",
                     "missing_permissions")

_SHADE_COLUMNS = ("id, owner_user_id, name, aliases, personality, sheet_digest, avatar_type, "
                  "(avatar IS NOT NULL) AS has_avatar, version, created_at, updated_at")
_DEPLOYMENT_COLUMNS = ("guild_id, shade_id, deployed_by, active, settings, previous_identity, "
                       "(previous_avatar IS NOT NULL) AS has_previous_avatar, "
                       "previous_avatar_type, identity_applied, identity_status, identity_error, "
                       "applied_version, created_at, updated_at")
_JSON_FIELDS = ("aliases", "personality", "settings", "previous_identity", "rules")


def _json(value: Any) -> Optional[str]:
    return None if value is None else json.dumps(value, ensure_ascii=False)


def _row(record) -> Optional[Dict[str, Any]]:
    if record is None:
        return None
    data = dict(record)
    for key in _JSON_FIELDS:
        if isinstance(data.get(key), str):
            try:
                data[key] = json.loads(data[key])
            except ValueError:
                data[key] = None
    if "avatar" in data and data["avatar"] is not None:
        data["avatar"] = bytes(data["avatar"])
    return data


def _affected(status: Any) -> int:
    try:
        return int(str(status).split()[-1])
    except (ValueError, IndexError):
        return 0


class CustomShadesRepository:
    """``bot.db.custom_shades``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    # ------------------------------------------------------------------ #
    # shades
    # ------------------------------------------------------------------ #

    async def create_shade(self, *, owner_user_id: int, name: str, aliases: Sequence[str],
                           personality: Dict[str, Any], sheet_digest: str,
                           avatar: Optional[bytes] = None,
                           avatar_type: Optional[str] = None) -> Dict[str, Any]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(f"""
                INSERT INTO shades (owner_user_id, name, aliases, personality, sheet_digest,
                                    avatar, avatar_type)
                VALUES ($1, $2, $3::jsonb, $4::jsonb, $5, $6, $7)
                RETURNING {_SHADE_COLUMNS}
            """, owner_user_id, name, _json(list(aliases)), _json(personality), sheet_digest,
                avatar, avatar_type)
        return _row(row)

    async def get_shade(self, shade_id: int, *, with_avatar: bool = False
                        ) -> Optional[Dict[str, Any]]:
        columns = _SHADE_COLUMNS + (", avatar" if with_avatar else "")
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(f"SELECT {columns} FROM shades WHERE id = $1", shade_id)
        return _row(row)

    async def shades_of(self, owner_user_id: int, *, limit: int = 25) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT {_SHADE_COLUMNS} FROM shades WHERE owner_user_id = $1
                ORDER BY id LIMIT $2
            """, owner_user_id, limit)
        return [_row(r) for r in rows]

    async def count_owned(self, owner_user_id: int) -> int:
        async with self._pool.acquire() as conn:
            return int(await conn.fetchval(
                "SELECT count(*) FROM shades WHERE owner_user_id = $1", owner_user_id) or 0)

    async def update_sheet(self, shade_id: int, owner_user_id: int, *, name: str,
                           aliases: Sequence[str], personality: Dict[str, Any],
                           sheet_digest: str) -> Optional[Dict[str, Any]]:
        """New sheet (owner only: the WHERE clause is the guard). Bumps ``version``."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(f"""
                UPDATE shades SET name = $3, aliases = $4::jsonb, personality = $5::jsonb,
                       sheet_digest = $6, version = version + 1, updated_at = now()
                WHERE id = $1 AND owner_user_id = $2
                RETURNING {_SHADE_COLUMNS}
            """, shade_id, owner_user_id, name, _json(list(aliases)), _json(personality),
                sheet_digest)
        return _row(row)

    async def set_avatar(self, shade_id: int, owner_user_id: int, *,
                         avatar: Optional[bytes], avatar_type: Optional[str]
                         ) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(f"""
                UPDATE shades SET avatar = $3, avatar_type = $4, version = version + 1,
                       updated_at = now()
                WHERE id = $1 AND owner_user_id = $2
                RETURNING {_SHADE_COLUMNS}
            """, shade_id, owner_user_id, avatar, avatar_type)
        return _row(row)

    async def delete_shade(self, shade_id: int, owner_user_id: int) -> bool:
        """Delete (owner only). Its deployments go with it (ON DELETE CASCADE)."""
        async with self._pool.acquire() as conn:
            done = await conn.execute(
                "DELETE FROM shades WHERE id = $1 AND owner_user_id = $2",
                shade_id, owner_user_id)
        return _affected(done) > 0

    # ------------------------------------------------------------------ #
    # shade_deployments
    # ------------------------------------------------------------------ #

    async def deployment(self, guild_id: int) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT {_DEPLOYMENT_COLUMNS} FROM shade_deployments WHERE guild_id = $1",
                guild_id)
        return _row(row)

    async def previous_avatar(self, guild_id: int) -> Tuple[Optional[bytes], Optional[str]]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT previous_avatar, previous_avatar_type FROM shade_deployments
                WHERE guild_id = $1
            """, guild_id)
        if row is None or row["previous_avatar"] is None:
            return None, None
        return bytes(row["previous_avatar"]), row["previous_avatar_type"]

    async def deployments_of(self, shade_id: int, *, limit: int = 1000
                             ) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(f"""
                SELECT {_DEPLOYMENT_COLUMNS} FROM shade_deployments WHERE shade_id = $1
                ORDER BY guild_id LIMIT $2
            """, shade_id, limit)
        return [_row(r) for r in rows]

    async def upsert_deployment(self, *, guild_id: int, shade_id: int,
                                deployed_by: int) -> Dict[str, Any]:
        """Deploy ``shade_id`` on ``guild_id`` (replaces the server's previous one).

        The stored previous identity and ``identity_applied`` are kept: they
        describe what Discord shows, not which shade is deployed.
        """
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(f"""
                INSERT INTO shade_deployments (guild_id, shade_id, deployed_by)
                VALUES ($1, $2, $3)
                ON CONFLICT (guild_id) DO UPDATE SET
                    shade_id = EXCLUDED.shade_id, deployed_by = EXCLUDED.deployed_by,
                    active = TRUE, identity_status = 'pending', identity_error = NULL,
                    updated_at = now()
                RETURNING {_DEPLOYMENT_COLUMNS}
            """, guild_id, shade_id, deployed_by)
        return _row(row)

    async def save_previous_identity(self, guild_id: int, identity: Dict[str, Any],
                                     avatar: Optional[bytes], avatar_type: Optional[str]) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("""
                UPDATE shade_deployments SET previous_identity = $2::jsonb,
                       previous_avatar = $3, previous_avatar_type = $4, updated_at = now()
                WHERE guild_id = $1
            """, guild_id, _json(identity), avatar, avatar_type)

    async def set_identity_state(self, guild_id: int, *, status: str,
                                 applied: Optional[bool] = None, error: Optional[str] = None,
                                 version: Optional[int] = None) -> None:
        if status not in IDENTITY_STATUSES:
            raise ValueError(f"unknown identity status {status!r}")
        async with self._pool.acquire() as conn:
            await conn.execute("""
                UPDATE shade_deployments SET identity_status = $2,
                       identity_applied = COALESCE($3, identity_applied),
                       identity_error = $4,
                       applied_version = COALESCE($5, applied_version), updated_at = now()
                WHERE guild_id = $1
            """, guild_id, status, applied, (error or None) and str(error)[:300], version)

    async def deactivate(self, guild_id: int) -> bool:
        async with self._pool.acquire() as conn:
            done = await conn.execute("""
                UPDATE shade_deployments SET active = FALSE, updated_at = now()
                WHERE guild_id = $1
            """, guild_id)
        return _affected(done) > 0

    async def delete_deployment(self, guild_id: int) -> bool:
        async with self._pool.acquire() as conn:
            done = await conn.execute("DELETE FROM shade_deployments WHERE guild_id = $1",
                                      guild_id)
        return _affected(done) > 0

    # ------------------------------------------------------------------ #
    # shade_guild_rules (versioned)
    # ------------------------------------------------------------------ #

    async def current_rules(self, guild_id: int) -> Tuple[int, List[str]]:
        """``(version, rules)`` in force; ``(0, [])`` when the server never set any."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT version, rules FROM shade_guild_rules WHERE guild_id = $1
                ORDER BY version DESC LIMIT 1
            """, guild_id)
        data = _row(row)
        if not data:
            return 0, []
        return int(data["version"]), [str(r) for r in (data.get("rules") or [])]

    async def save_rules(self, guild_id: int, rules: Sequence[str],
                         created_by: Optional[int]) -> int:
        """A new version (the next number), older versions pruned. Returns it."""
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                version = await conn.fetchval("""
                    INSERT INTO shade_guild_rules (guild_id, version, rules, created_by)
                    SELECT $1, COALESCE(MAX(version), 0) + 1, $2::jsonb, $3
                    FROM shade_guild_rules WHERE guild_id = $1
                    RETURNING version
                """, guild_id, _json(list(rules)), created_by)
                await conn.execute("""
                    DELETE FROM shade_guild_rules WHERE guild_id = $1 AND version <= $2
                """, guild_id, int(version) - RULE_VERSIONS_KEPT)
        return int(version)
