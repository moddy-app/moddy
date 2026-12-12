"""``action_runs``: one row per action run, refusals included (PLAN §7.5, P1-08).

Exposed as ``bot.db.actions`` (a namespace, like ``bot.db.shades``). Written
in the background by ``actions/runner.py``; read by the dashboard
(docs/integration/SHADES_INTEGRATION.md). Every query is parameterised.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional

logger = logging.getLogger("moddy.database.actions")

RUN_STATUSES = ("ok", "refused", "failed", "simulated",
                # P2-01: a request waiting for the requester / an approver,
                # claimed while it runs, or closed without running.
                "pending_confirmation", "pending_approval", "running",
                "cancelled", "denied", "expired")
PENDING_STATUSES = ("pending_confirmation", "pending_approval")
SURFACES = ("slash", "button", "shade", "dashboard", "system")


def _json(value: Any) -> Optional[str]:
    return None if value is None else json.dumps(value, ensure_ascii=False, default=str)


class ActionsRepository:
    """``bot.db.actions``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    async def insert_run(self, *, action_id: str, surface: str, status: str,
                         guild_id: Optional[int] = None, channel_id: Optional[int] = None,
                         actor_id: Optional[int] = None, via_shade: Optional[str] = None,
                         turn_id: Optional[str] = None, risk: Optional[int] = None,
                         params: Any = None, refusal_reason: Optional[str] = None,
                         result: Any = None, undo_of: Optional[int] = None,
                         requested_by: Optional[int] = None, expires_at: Any = None,
                         params_hash: Optional[str] = None,
                         judge_verdict: Optional[str] = None,
                         judge_reason: Optional[str] = None,
                         confirmation: Optional[str] = None,
                         snapshot: Any = None) -> int:
        if status not in RUN_STATUSES:
            raise ValueError(f"unknown action run status {status!r}")
        if surface not in SURFACES:
            raise ValueError(f"unknown action surface {surface!r}")
        async with self._pool.acquire() as conn:
            return await conn.fetchval("""
                INSERT INTO action_runs (action_id, guild_id, channel_id, actor_id, surface,
                                         via_shade, turn_id, risk, params, status,
                                         refusal_reason, result, undo_of, requested_by,
                                         expires_at, params_hash, judge_verdict, judge_reason,
                                         confirmation, snapshot)
                VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9::jsonb, $10, $11, $12::jsonb, $13,
                        $14, $15, $16, $17, $18, $19, $20::jsonb)
                RETURNING id
            """, action_id, guild_id, channel_id, actor_id, surface, via_shade, turn_id, risk,
                _json(params or {}), status, refusal_reason, _json(result), undo_of,
                requested_by, expires_at, params_hash, judge_verdict, judge_reason,
                confirmation, _json(snapshot))

    async def recent_runs(self, guild_id: int, *, limit: int = 50) -> List[Dict[str, Any]]:
        limit = max(1, min(int(limit), 500))
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT * FROM action_runs WHERE guild_id = $1
                ORDER BY created_at DESC LIMIT $2
            """, guild_id, limit)
        return [dict(r) for r in rows]

    async def runs_of_turn(self, turn_id: str) -> List[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch("""
                SELECT * FROM action_runs WHERE turn_id = $1 ORDER BY id
            """, turn_id)
        return [dict(r) for r in rows]

    # ------------------------------------------------------------------ #
    # Pending requests (P2-01: confirmation, delegation)
    # ------------------------------------------------------------------ #

    @staticmethod
    def _row(row) -> Optional[Dict[str, Any]]:
        if row is None:
            return None
        data = dict(row)
        for key in ("params", "result", "snapshot"):
            if isinstance(data.get(key), str):
                try:
                    data[key] = json.loads(data[key])
                except ValueError:
                    pass
        return data

    async def get_run(self, run_id: int) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("SELECT * FROM action_runs WHERE id = $1", run_id)
        return self._row(row)

    async def claim_run(self, run_id: int, from_status: str) -> Optional[Dict[str, Any]]:
        """Atomically move a pending request to ``running``.

        None when it was not in ``from_status`` any more (someone was faster,
        or it was closed): the caller must then do nothing.
        """
        if from_status not in PENDING_STATUSES:
            return None
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("""
                UPDATE action_runs SET status = 'running'
                WHERE id = $1 AND status = $2
                RETURNING *
            """, run_id, from_status)
        return self._row(row)

    async def finish_run(self, run_id: int, *, status: str, result: Any = None,
                         refusal_reason: Optional[str] = None,
                         approved_by: Optional[int] = None,
                         confirmed_by: Optional[int] = None, snapshot: Any = None) -> None:
        if status not in RUN_STATUSES or status in PENDING_STATUSES + ("running",):
            raise ValueError(f"not a final action run status {status!r}")
        async with self._pool.acquire() as conn:
            await conn.execute("""
                UPDATE action_runs
                SET status = $2, result = COALESCE($3::jsonb, result),
                    refusal_reason = $4,
                    approved_by = COALESCE($5, approved_by),
                    confirmed_by = COALESCE($6, confirmed_by),
                    snapshot = COALESCE($7::jsonb, snapshot),
                    resolved_at = now()
                WHERE id = $1
            """, run_id, status, _json(result), refusal_reason, approved_by, confirmed_by,
                _json(snapshot))

    async def open_request_of(self, guild_id: Optional[int],
                              user_id: int) -> Optional[Dict[str, Any]]:
        """The member's approval request still waiting here, if any (one at a time)."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT * FROM action_runs
                WHERE guild_id = $1 AND requested_by = $2 AND status = 'pending_approval'
                  AND (expires_at IS NULL OR expires_at > now())
                ORDER BY id DESC LIMIT 1
            """, guild_id, user_id)
        return self._row(row)

    async def set_approval_message(self, run_id: int, message_id: int) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute("""
                UPDATE action_runs SET approval_message_id = $2 WHERE id = $1
            """, run_id, message_id)

    # ------------------------------------------------------------------ #
    # Undo and pins (P2-04)
    # ------------------------------------------------------------------ #

    async def undone_by(self, run_id: int) -> Optional[Dict[str, Any]]:
        """The successful run that reversed ``run_id`` (``undo_of``), if any."""
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow("""
                SELECT * FROM action_runs WHERE undo_of = $1 AND status = 'ok'
                ORDER BY id LIMIT 1
            """, run_id)
        return self._row(row)

    async def shade_pinned(self, guild_id: int, message_id: int) -> bool:
        """A shade pinned this message (a ``messages.pin`` it ran, ``ok``).

        What a shade may unpin on its own (PLAN §6.4 bis): only its own pins.
        """
        async with self._pool.acquire() as conn:
            found = await conn.fetchval("""
                SELECT 1 FROM action_runs
                WHERE guild_id = $1 AND action_id = 'messages.pin' AND status = 'ok'
                  AND via_shade IS NOT NULL
                  AND result -> 'done' ->> 'message_id' = $2
                LIMIT 1
            """, guild_id, str(int(message_id)))
        return bool(found)
