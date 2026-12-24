"""Mass actions in progress — one row per server (``mass_actions``).

The row holds the exact targets the moderator confirmed and how far Moddy got,
so a restart continues where it stopped instead of recomputing a list that may
have changed. ``runner`` + ``heartbeat_at`` are a lease: a process works on a
row only while it renews it, and a row nobody renews is taken over
(:meth:`claim_mass_actions`). Two overlapping deployments therefore never run
the same action twice. The row is deleted when the action ends; the audit stays
in ``action_runs``. See docs/features/MASS_ACTIONS.md.
"""

from typing import Any, Dict, List, Optional, Sequence

#: A running action whose lease was not renewed for this long is taken over.
STALE_AFTER_SQL = "60 seconds"

_STATE = ("id, guild_id, kind, role_id, actor_id, target, filter_role_id, reason, channel_id, "
          "message_id, status, total, position, done, skipped, failed, failed_ids, "
          "cancelled_by, created_at")


class MassActionRepository:
    """Mass actions in progress (``mass_actions``)."""

    async def create_mass_action(self, *, guild_id: int, kind: str, role_id: Optional[int],
                                 actor_id: int, target: Optional[str],
                                 filter_role_id: Optional[int], reason: Optional[str],
                                 targets: Sequence[int], runner: str) -> Optional[Dict[str, Any]]:
        """Reserve the server and store the targets. ``None``: one already runs there."""
        async with self.pool.acquire() as conn:
            # Reserved but never started (a crash in between): nothing was done.
            await conn.execute(f"""
                DELETE FROM mass_actions WHERE guild_id = $1 AND status = 'starting'
                  AND heartbeat_at < now() - interval '{STALE_AFTER_SQL}'
            """, guild_id)
            row = await conn.fetchrow(f"""
                INSERT INTO mass_actions (guild_id, kind, role_id, actor_id, target,
                                          filter_role_id, reason, targets, total, runner)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8::bigint[], $9, $10)
                ON CONFLICT (guild_id) DO NOTHING
                RETURNING {_STATE}
            """, guild_id, kind, role_id, actor_id, target, filter_role_id, reason,
                targets, len(targets), runner)
        return dict(row) if row else None

    async def start_mass_action(self, action_id: int, channel_id: int, message_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE mass_actions SET status = 'running', channel_id = $2, message_id = $3,
                                        heartbeat_at = now()
                WHERE id = $1
            """, action_id, channel_id, message_id)

    async def get_mass_action(self, *, action_id: Optional[int] = None,
                              guild_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """The state of an action (without its targets), by id and / or server."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(f"""
                SELECT {_STATE} FROM mass_actions
                WHERE ($1::bigint IS NULL OR id = $1) AND ($2::bigint IS NULL OR guild_id = $2)
                LIMIT 1
            """, action_id, guild_id)
        return dict(row) if row else None

    async def get_mass_action_targets(self, action_id: int) -> List[int]:
        async with self.pool.acquire() as conn:
            return await conn.fetchval(
                "SELECT targets FROM mass_actions WHERE id = $1", action_id) or []

    async def save_mass_action(self, action_id: int, runner: str, *, position: int, done: int,
                               skipped: int, failed: int, failed_ids: Sequence[int]
                               ) -> Optional[Dict[str, Any]]:
        """Store the progress and renew the lease.

        Returns ``{"cancelled_by"}``, or ``None`` when the row is gone or held by
        another process: the caller must stop working on it.
        """
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow("""
                UPDATE mass_actions SET position = $3, done = $4, skipped = $5, failed = $6,
                                        failed_ids = $7::bigint[], heartbeat_at = now()
                WHERE id = $1 AND runner = $2
                RETURNING cancelled_by
            """, action_id, runner, position, done, skipped, failed, list(failed_ids))
        return dict(row) if row else None

    async def release_mass_action(self, action_id: int, runner: str) -> None:
        """Give the lease up, so another process can continue at once."""
        async with self.pool.acquire() as conn:
            await conn.execute("""
                UPDATE mass_actions SET heartbeat_at = 'epoch' WHERE id = $1 AND runner = $2
            """, action_id, runner)

    async def cancel_mass_action(self, action_id: int, user_id: int) -> Optional[Dict[str, Any]]:
        """Ask an action to stop. ``None`` when it is over."""
        async with self.pool.acquire() as conn:
            row = await conn.fetchrow(f"""
                UPDATE mass_actions SET cancelled_by = COALESCE(cancelled_by, $2)
                WHERE id = $1 RETURNING {_STATE}
            """, action_id, user_id)
        return dict(row) if row else None

    async def delete_mass_action(self, action_id: int, runner: Optional[str] = None) -> bool:
        async with self.pool.acquire() as conn:
            result = await conn.execute(
                "DELETE FROM mass_actions WHERE id = $1 AND ($2::text IS NULL OR runner = $2)",
                action_id, runner)
        return result.endswith("1")

    async def delete_guild_mass_action(self, guild_id: int) -> None:
        async with self.pool.acquire() as conn:
            await conn.execute("DELETE FROM mass_actions WHERE guild_id = $1", guild_id)

    async def claim_mass_actions(self, runner: str, exclude: Sequence[int] = (),
                                 limit: int = 10) -> List[Dict[str, Any]]:
        """Take over the running actions nobody works on any more (a restart)."""
        async with self.pool.acquire() as conn:
            rows = await conn.fetch(f"""
                UPDATE mass_actions SET runner = $1, heartbeat_at = now()
                WHERE id IN (
                    SELECT id FROM mass_actions
                    WHERE status = 'running' AND NOT (id = ANY($2::bigint[]))
                      AND heartbeat_at < now() - interval '{STALE_AFTER_SQL}'
                    ORDER BY heartbeat_at LIMIT $3
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING {_STATE}
            """, runner, list(exclude), limit)
        return [dict(row) for row in rows]
