"""Staff team (the ``staff`` module): history of rank changes and absences.

Who holds a post is read from Discord roles, never stored here. The backend
reads both tables, only the bot writes them. See docs/features/STAFF_TEAM.md.
"""

import json
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional, Union

Id = Union[str, uuid.UUID]


def _uuid(value: Id) -> Optional[uuid.UUID]:
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


def _row(record: Any) -> Optional[Dict[str, Any]]:
    if record is None:
        return None
    row = dict(record)
    if isinstance(row.get("data"), str):
        try:
            row["data"] = json.loads(row["data"])
        except ValueError:
            row["data"] = {}
    return row


class StaffTeamRepository:
    """``staff_events`` and ``staff_absences``."""

    async def add_staff_event(self, *, guild_id: int, user_id: int, kind: str,
                              actor_id: Optional[int] = None, ladder_id: Optional[str] = None,
                              pole_name: Optional[str] = None,
                              from_grade_id: Optional[str] = None,
                              to_grade_id: Optional[str] = None, from_name: Optional[str] = None,
                              to_name: Optional[str] = None, reason: Optional[str] = None,
                              source: str = "command",
                              data: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                """
                INSERT INTO staff_events (id, guild_id, user_id, actor_id, kind, ladder_id,
                    pole_name, from_grade_id, to_grade_id, from_name, to_name, reason, source, data)
                VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14::jsonb)
                RETURNING *
                """,
                uuid.uuid4(), guild_id, user_id, actor_id, kind, ladder_id, pole_name,
                from_grade_id, to_grade_id, from_name, to_name, reason, source,
                json.dumps(data or {})))

    async def list_staff_events(self, guild_id: int, *, user_id: Optional[int] = None,
                                limit: int = 10) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM staff_events WHERE guild_id = $1 "
                "AND ($2::bigint IS NULL OR user_id = $2) ORDER BY created_at DESC LIMIT $3",
                guild_id, user_id, limit)
        return [_row(r) for r in rows]

    async def create_staff_absence(self, *, guild_id: int, user_id: int, starts_at: datetime,
                                   ends_at: datetime, reason: Optional[str],
                                   status: str) -> Optional[Dict[str, Any]]:
        """``None`` when it overlaps a pending or approved absence of this person."""
        async with self.pool.acquire() as conn:
            async with conn.transaction():
                # Two clicks at once must not both pass the overlap check.
                await conn.execute("SELECT pg_advisory_xact_lock(hashtext($1))",
                                   f"staff_absence:{guild_id}:{user_id}")
                clash = await conn.fetchval(
                    "SELECT 1 FROM staff_absences WHERE guild_id = $1 AND user_id = $2 "
                    "AND status IN ('pending','approved') AND starts_at < $4 AND ends_at > $3",
                    guild_id, user_id, starts_at, ends_at)
                if clash:
                    return None
                return _row(await conn.fetchrow(
                    "INSERT INTO staff_absences (id, guild_id, user_id, starts_at, ends_at, "
                    "reason, status) VALUES ($1,$2,$3,$4,$5,$6,$7) RETURNING *",
                    uuid.uuid4(), guild_id, user_id, starts_at, ends_at, reason, status))

    async def get_staff_absence(self, guild_id: int, absence_id: Id) -> Optional[Dict[str, Any]]:
        key = _uuid(absence_id)
        if key is None:
            return None
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                "SELECT * FROM staff_absences WHERE guild_id = $1 AND id = $2", guild_id, key))

    async def list_staff_absences(self, guild_id: int, *, user_id: Optional[int] = None,
                                  limit: int = 25) -> List[Dict[str, Any]]:
        """Pending and approved absences that are not over, soonest first."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM staff_absences WHERE guild_id = $1 "
                "AND ($2::bigint IS NULL OR user_id = $2) "
                "AND status IN ('pending','approved') AND ends_at > now() "
                "ORDER BY starts_at LIMIT $3", guild_id, user_id, limit)
        return [_row(r) for r in rows]

    async def decide_staff_absence(self, absence_id: Id, *, status: str, decided_by: int,
                                   reason: Optional[str] = None,
                                   expected: tuple = ("pending",)) -> Optional[Dict[str, Any]]:
        """Atomic: ``None`` when someone else already moved it on."""
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                "UPDATE staff_absences SET status = $2, decided_by = $3, decision_reason = $4, "
                "decided_at = now() WHERE id = $1 AND status = ANY($5::text[]) RETURNING *",
                _uuid(absence_id), status, decided_by, reason, list(expected)))

    async def set_staff_absence(self, absence_id: Id, **fields: Any) -> None:
        allowed = ("status", "channel_id", "message_id", "role_given")
        keys = [k for k in fields if k in allowed]
        if not keys:
            return
        sets = ", ".join(f"{k} = ${i}" for i, k in enumerate(keys, start=2))
        async with self.pool.acquire() as conn:
            await conn.execute(f"UPDATE staff_absences SET {sets} WHERE id = $1",
                               _uuid(absence_id), *[fields[k] for k in keys])

    async def due_staff_absences(self, limit: int = 100) -> List[Dict[str, Any]]:
        """Rows the sweeper has something to do with: to start or to finish."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT * FROM staff_absences
                WHERE (status = 'approved' AND starts_at <= now() AND ends_at > now()
                       AND NOT role_given)
                   OR (status IN ('approved','pending') AND ends_at <= now())
                   OR (status = 'cancelled' AND role_given)
                ORDER BY ends_at LIMIT $1
                """, limit)
        return [_row(r) for r in rows]

    async def has_current_staff_absence(self, guild_id: int, user_id: int,
                                        excluding: Id) -> bool:
        async with self.pool.acquire() as conn:
            return bool(await conn.fetchval(
                "SELECT 1 FROM staff_absences WHERE guild_id = $1 AND user_id = $2 AND id <> $3 "
                "AND status = 'approved' AND starts_at <= now() AND ends_at > now()",
                guild_id, user_id, _uuid(excluding)))
