"""Pay-as-you-go credits (Shades P2-19, PLAN §14.5): ``guild_credit_accounts``
and the append-only ``shade_usage_ledger``.

Exposed as ``bot.db.credits`` (built on first access: RAM budget). Who writes
what is the contract of ``docs/integration/SHADES_CREDITS.md``: the backend
owns the account rows and the ``topup`` / ``refund`` / ``adjustment`` ledger
rows; the bot appends ``debit`` rows and writes ``balance_micros`` /
``verified_at`` only. The ledger refuses UPDATE and DELETE (trigger).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

_ACCOUNT_COLUMNS = ("guild_id, payer_user_id, status, quality, daily_cap_micros, "
                    "monthly_cap_micros, low_balance_micros, balance_micros, verified_at")


class ShadeCreditsRepository:
    """``bot.db.credits``."""

    def __init__(self, db):
        self._db = db

    @property
    def _pool(self):
        pool = getattr(self._db, "pool", None)
        if pool is None:
            raise RuntimeError("database not connected")
        return pool

    async def get_account(self, guild_id: int) -> Optional[Dict[str, Any]]:
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                f"SELECT {_ACCOUNT_COLUMNS} FROM guild_credit_accounts WHERE guild_id = $1",
                int(guild_id))
        return dict(row) if row else None

    async def active_guilds(self) -> List[int]:
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                "SELECT guild_id FROM guild_credit_accounts WHERE status = 'active'")
        return [int(r["guild_id"]) for r in rows]

    async def set_reference_balance(self, guild_id: int, balance: int) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                "UPDATE guild_credit_accounts SET balance_micros = $2, verified_at = now() "
                "WHERE guild_id = $1", int(guild_id), int(balance))

    async def append_debit(self, *, guild_id: int, credits_micros: int,
                           provider_cost_micros: int, turn_id: Optional[str],
                           model: Optional[str], tokens_in: int, tokens_out: int,
                           usage: Dict[str, int]) -> None:
        async with self._pool.acquire() as conn:
            await conn.execute(
                """
                INSERT INTO shade_usage_ledger (guild_id, kind, credits_micros,
                    provider_cost_micros, turn_id, model, tokens_in, tokens_out, usage)
                VALUES ($1, 'debit', $2, $3, $4, $5, $6, $7, $8::jsonb)
                """,
                int(guild_id), -abs(int(credits_micros)), int(provider_cost_micros), turn_id,
                model, int(tokens_in), int(tokens_out), json.dumps(usage or {}))

    async def append_topup(self, *, guild_id: int, credits_micros: int, external_id: str,
                           payer_user_id: Optional[int]) -> bool:
        """Idempotent on ``external_id``: True when the row was added now."""
        async with self._pool.acquire() as conn:
            result = await conn.execute(
                """
                INSERT INTO shade_usage_ledger (guild_id, kind, credits_micros, external_id,
                                                payer_user_id)
                VALUES ($1, 'topup', $2, $3, $4)
                ON CONFLICT (external_id) DO NOTHING
                """,
                int(guild_id), int(credits_micros), external_id, payer_user_id)
        try:
            return int(str(result).split()[-1]) > 0
        except (ValueError, IndexError):
            return False

    async def totals(self, guild_id: int, *, now: Optional[datetime] = None) -> Dict[str, int]:
        """Balance (sum of the ledger) and the debits of this UTC day / month."""
        now = now or datetime.now(timezone.utc)
        day = now.replace(hour=0, minute=0, second=0, microsecond=0)
        month = day.replace(day=1)
        async with self._pool.acquire() as conn:
            row = await conn.fetchrow(
                """
                SELECT COALESCE(SUM(credits_micros), 0) AS balance,
                       COALESCE(-SUM(credits_micros) FILTER (
                           WHERE kind = 'debit' AND created_at >= $2), 0) AS day,
                       COALESCE(-SUM(credits_micros) FILTER (
                           WHERE kind = 'debit' AND created_at >= $3), 0) AS month
                FROM shade_usage_ledger WHERE guild_id = $1
                """,
                int(guild_id), day, month)
        return {"balance": int(row["balance"]), "day": int(row["day"]),
                "month": int(row["month"])}

    async def per_day(self, guild_id: int, *, days: int = 7) -> List[Dict[str, Any]]:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT (created_at AT TIME ZONE 'UTC')::date AS day,
                       -SUM(credits_micros) AS credits, COUNT(*) AS turns
                FROM shade_usage_ledger
                WHERE guild_id = $1 AND kind = 'debit' AND created_at >= $2
                GROUP BY 1 ORDER BY 1 DESC
                """,
                int(guild_id), since)
        return [{"day": str(r["day"]), "credits": int(r["credits"]), "turns": int(r["turns"])}
                for r in rows]

    async def per_usage(self, guild_id: int, *, days: int = 30) -> Dict[str, int]:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        async with self._pool.acquire() as conn:
            rows = await conn.fetch(
                """
                SELECT u.key AS usage, SUM(u.value::bigint) AS credits
                FROM shade_usage_ledger l, jsonb_each_text(l.usage) u
                WHERE l.guild_id = $1 AND l.kind = 'debit' AND l.created_at >= $2
                GROUP BY 1
                """,
                int(guild_id), since)
        return {str(r["usage"]): int(r["credits"]) for r in rows}

    async def average_debit(self, guild_id: int, *, days: int = 30) -> Optional[int]:
        since = datetime.now(timezone.utc) - timedelta(days=days)
        async with self._pool.acquire() as conn:
            value = await conn.fetchval(
                "SELECT AVG(-credits_micros) FROM shade_usage_ledger "
                "WHERE guild_id = $1 AND kind = 'debit' AND created_at >= $2",
                int(guild_id), since)
        return None if value is None else int(value)
