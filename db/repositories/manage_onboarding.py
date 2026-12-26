"""What happens after a server moves from Manage, as ``bot.db.manage_onboarding``.

Three tables: the arrival message of each server (one, ever), what the server
may still receive (recaps, proposals), and who already has the founder badge.
Every "once" is decided by the database, so it holds after a restart.
"""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional

from core.managemigration.onboarding import PROPOSAL_INTERVAL, after_refusal

_RECAP_COLUMNS = {7: "recap_7_at", 30: "recap_30_at"}


def _arrival(row) -> Optional[Dict[str, Any]]:
    if row is None:
        return None
    data = dict(row)
    payload = data.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except ValueError:
            payload = {}
    data["payload"] = payload or {}
    return data


class ManageOnboardingRepository:
    """``bot.db.manage_onboarding``. Needs the owning database for its pool."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    # -- the arrival message -------------------------------------------- #

    async def queue_arrival(self, guild_id: int, user_id: int, transfer_id: str,
                            variant: str, payload: Dict[str, Any]) -> bool:
        """Reserve the server's arrival message. False when it already has one;
        a message that reported a failure may be followed by the success."""
        async with self._pool.acquire() as conn:
            return await conn.fetchval(
                """
                INSERT INTO manage_onboarding_arrivals
                    (guild_id, user_id, transfer_id, variant, payload)
                VALUES ($1, $2, $3, $4, $5::jsonb)
                ON CONFLICT (guild_id) DO UPDATE
                   SET user_id = EXCLUDED.user_id, transfer_id = EXCLUDED.transfer_id,
                       variant = EXCLUDED.variant, payload = EXCLUDED.payload,
                       status = 'queued', queued_at = now()
                 WHERE manage_onboarding_arrivals.variant = 'failed'
                   AND EXCLUDED.variant <> 'failed'
                RETURNING TRUE
                """,
                guild_id, user_id, transfer_id, variant, json.dumps(payload)) is True

    async def mark_classic(self, guild_id: int, user_id: int) -> None:
        """The usual welcome went out instead: never send the arrival one too."""
        async with self._pool.acquire() as conn:
            await conn.execute(
                "INSERT INTO manage_onboarding_arrivals "
                "(guild_id, user_id, variant, status) VALUES ($1, $2, 'classic', 'sent') "
                "ON CONFLICT (guild_id) DO NOTHING", guild_id, user_id)

    async def get_arrival(self, guild_id: int) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            return _arrival(await conn.fetchrow(
                "SELECT * FROM manage_onboarding_arrivals WHERE guild_id = $1", guild_id))

    async def take_arrival(self, guild_id: int) -> Optional[Dict[str, Any]]:
        """Claim a queued message to send it. At most once: a crash while
        sending is not retried."""
        async with self._pool.acquire() as conn:
            return _arrival(await conn.fetchrow(
                "UPDATE manage_onboarding_arrivals SET status = 'sending' "
                "WHERE guild_id = $1 AND status = 'queued' RETURNING *", guild_id))

    async def close_arrival(self, guild_id: int, delivered: bool) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "UPDATE manage_onboarding_arrivals SET status = $2, sent_at = now() "
                "WHERE guild_id = $1", guild_id, "sent" if delivered else "undelivered")

    async def requeue_arrival(self, guild_id: int) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "UPDATE manage_onboarding_arrivals SET status = 'queued' "
                "WHERE guild_id = $1 AND status = 'sending'", guild_id)

    async def queued_arrivals(self, limit: int = 50) -> List[int]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT guild_id FROM manage_onboarding_arrivals "
                "WHERE status = 'queued' AND queued_at < now() - interval '1 minute' "
                "ORDER BY queued_at LIMIT $1", limit)
        return [row["guild_id"] for row in rows]

    # -- the server ------------------------------------------------------ #

    async def record_server(self, guild_id: int, *, moved: int, premium: bool,
                            now: datetime) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO manage_onboarding_servers
                    (guild_id, transferred_at, moved, premium_eligible)
                VALUES ($1, $2, $3, $4)
                ON CONFLICT (guild_id) DO UPDATE
                   SET moved = GREATEST(manage_onboarding_servers.moved, EXCLUDED.moved),
                       premium_eligible = manage_onboarding_servers.premium_eligible
                                          OR EXCLUDED.premium_eligible
                """,
                guild_id, now, moved, premium)

    async def get_server(self, guild_id: int) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT * FROM manage_onboarding_servers WHERE guild_id = $1", guild_id)
        return dict(row) if row else None

    async def recap_candidates(self, before: datetime, limit: int = 200
                               ) -> List[Dict[str, Any]]:
        """Transferred servers older than ``before`` with a recap left."""
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT * FROM manage_onboarding_servers WHERE moved > 0 "
                "AND transferred_at <= $1 AND (recap_7_at IS NULL OR recap_30_at IS NULL) "
                "ORDER BY transferred_at LIMIT $2", before, limit)
        return [dict(row) for row in rows]

    async def claim_recap(self, guild_id: int, days: int, now: datetime) -> bool:
        column = _RECAP_COLUMNS[days]
        async with self._pool.acquire() as conn:
            return await conn.fetchval(
                f"UPDATE manage_onboarding_servers SET {column} = $2 "
                f"WHERE guild_id = $1 AND {column} IS NULL RETURNING TRUE",
                guild_id, now) is True

    # -- proposals -------------------------------------------------------- #

    async def claim_proposal(self, guild_id: int, module_id: str, now: datetime) -> bool:
        """One proposal per week and per server, each module once, silence kept."""
        async with self._pool.acquire() as conn:
            return await conn.fetchval(
                """
                UPDATE manage_onboarding_servers
                   SET last_proposal_at = $3, proposed = array_append(proposed, $2)
                 WHERE guild_id = $1
                   AND (last_proposal_at IS NULL OR last_proposal_at <= $4)
                   AND (silenced_until IS NULL OR silenced_until <= $3)
                   AND NOT ($2 = ANY(proposed))
                RETURNING TRUE
                """,
                guild_id, module_id, now, now - PROPOSAL_INTERVAL) is True

    async def refuse_proposal(self, guild_id: int, module_id: str, now: datetime) -> None:
        """Count one "no", once per module however often the button is pressed."""
        async with self._pool.acquire() as conn:
            async with conn.transaction():
                row = await conn.fetchrow(
                    "SELECT refusals, refused FROM manage_onboarding_servers "
                    "WHERE guild_id = $1 FOR UPDATE", guild_id)
                if row is None or module_id in row["refused"]:
                    return
                refusals, silenced = after_refusal(row["refusals"], now)
                await conn.execute(
                    "UPDATE manage_onboarding_servers SET refusals = $2, "
                    "silenced_until = COALESCE($3, silenced_until), "
                    "refused = array_append(refused, $4) WHERE guild_id = $1",
                    guild_id, refusals, silenced, module_id)

    # -- founder badge ----------------------------------------------------- #

    async def claim_founder(self, user_id: int, guild_id: int) -> bool:
        async with self._pool.acquire() as conn:
            return await conn.fetchval(
                "INSERT INTO manage_onboarding_founders (user_id, guild_id) VALUES ($1, $2) "
                "ON CONFLICT (user_id) DO NOTHING RETURNING TRUE", user_id, guild_id) is True

    async def release_founder(self, user_id: int) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "DELETE FROM manage_onboarding_founders WHERE user_id = $1", user_id)
