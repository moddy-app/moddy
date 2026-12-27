"""Surveillances (``surveillances``). See docs/features/SURVEILLANCE.md.

One row per surveillance: ``draft`` (the setup card is open), ``active``,
``paused``, then ``ended`` until its retention passes. A member has at most one
running surveillance per server (partial unique index).
"""

from typing import Any, Dict, List, Optional


def _row(row) -> Optional[Dict[str, Any]]:
    return dict(row) if row is not None else None


class SurveillanceRepository:

    async def create_surveillance_draft(self, *, guild_id: int, target_id: int,
                                        opened_by: int, reason: str,
                                        duration_days: int) -> int:
        async with self.pool.acquire() as conn:
            return await conn.fetchval("""
                INSERT INTO surveillances (guild_id, target_id, opened_by, reason, duration_days)
                VALUES ($1, $2, $3, $4, $5) RETURNING id
            """, guild_id, target_id, opened_by, reason, duration_days)

    async def update_surveillance_draft(self, surveillance_id: int, *, mode: str,
                                        ping: bool, actions: List[str]) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE surveillances SET mode = $2, ping = $3, actions = $4
                WHERE id = $1 AND status = 'draft'
            """, surveillance_id, mode, ping, actions)

    async def get_surveillance(self, surveillance_id: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                "SELECT * FROM surveillances WHERE id = $1", surveillance_id))

    async def get_running_surveillance(self, guild_id: int, target_id: int
                                       ) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                "SELECT * FROM surveillances WHERE guild_id = $1 AND target_id = $2 "
                "AND status IN ('active', 'paused')", guild_id, target_id))

    async def list_surveillances(self, guild_id: int, *, running_only: bool = True
                                 ) -> List[Dict[str, Any]]:
        statuses = ["active", "paused"] if running_only else ["active", "paused", "ended"]
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM surveillances WHERE guild_id = $1 AND status = ANY($2) "
                "ORDER BY started_at DESC LIMIT 100", guild_id, statuses)
        return [dict(r) for r in rows]

    async def list_all_running_surveillances(self) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM surveillances WHERE status IN ('active', 'paused')")
        return [dict(r) for r in rows]

    async def start_surveillance(self, surveillance_id: int, *, mode: str, ping: bool,
                                 actions: List[str], forum_id: Optional[int],
                                 thread_id: Optional[int]) -> Optional[Dict[str, Any]]:
        """``draft`` -> ``active``. ``None``: no longer a draft. Raises
        ``UniqueViolationError`` when the member already has a running one."""
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow("""
                UPDATE surveillances SET status = 'active', mode = $2, ping = $3,
                    actions = $4, forum_id = $5, thread_id = $6, started_at = now(),
                    ends_at = now() + make_interval(days => duration_days)
                WHERE id = $1 AND status = 'draft' RETURNING *
            """, surveillance_id, mode, ping, actions, forum_id, thread_id))

    async def set_surveillance_thread(self, surveillance_id: int, thread_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("UPDATE surveillances SET thread_id = $2 WHERE id = $1",
                               surveillance_id, thread_id)

    async def set_surveillance_paused(self, surveillance_id: int, paused: bool
                                      ) -> Optional[Dict[str, Any]]:
        """Pause or resume. The end date does not move: a pause never extends
        a surveillance past the maximum duration."""
        before, after = ("active", "paused") if paused else ("paused", "active")
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow(
                "UPDATE surveillances SET status = $3 WHERE id = $1 AND status = $2 "
                "RETURNING *", surveillance_id, before, after))

    async def end_surveillance(self, surveillance_id: int, *, ended_by: Optional[int],
                               retention_days: int) -> Optional[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            return _row(await conn.fetchrow("""
                UPDATE surveillances SET status = 'ended', ended_at = now(), ended_by = $2,
                    purge_after = now() + make_interval(days => $3)
                WHERE id = $1 AND status IN ('active', 'paused') RETURNING *
            """, surveillance_id, ended_by, retention_days))

    async def list_expired_surveillances(self) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM surveillances WHERE status IN ('active', 'paused') "
                "AND ends_at <= now() LIMIT 100")
        return [dict(r) for r in rows]

    async def list_purgeable_surveillances(self) -> List[Dict[str, Any]]:
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM surveillances WHERE status = 'ended' "
                "AND purge_after <= now() LIMIT 50")
        return [dict(r) for r in rows]

    async def delete_surveillance(self, surveillance_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("DELETE FROM surveillances WHERE id = $1", surveillance_id)

    async def delete_stale_surveillance_drafts(self) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM surveillances WHERE status = 'draft' "
                "AND created_at < now() - interval '1 hour'")
