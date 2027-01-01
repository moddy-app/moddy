"""
Hard monthly cap, in dollars, on what Moddy spends at a provider.

Before each attempt the highest possible cost is reserved in PostgreSQL with a
conditional ``UPDATE``. If it would go over the cap, or if the database cannot
answer, the call is not made. The real cost then replaces the reservation;
without one (timeout, provider failure) the reservation stays.

The month is the provider's (AWS bills in UTC). Brocoli has its own cap in the
same table, under another scope (backend, ``app/ai/budget.py``).
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from .errors import BudgetExceededError

logger = logging.getLogger("moddy.gateway.budget")

_RESERVE = """
INSERT INTO ai_spending AS s (scope, month, usd) VALUES ($1, $2, $3)
ON CONFLICT (scope, month) DO UPDATE SET usd = s.usd + EXCLUDED.usd
WHERE s.usd + EXCLUDED.usd <= $4
RETURNING usd
"""
_SETTLE = "UPDATE ai_spending SET usd = GREATEST(0, usd + $3) WHERE scope = $1 AND month = $2"


class Spending:
    """The reservation of one attempt."""

    def __init__(self, budget: "MonthlyBudget", month: str, reserved: float):
        self._budget, self._month, self._reserved = budget, month, reserved

    async def settle(self, cost: float) -> None:
        """What it really cost; ``0`` when the provider refused the request."""
        delta, self._reserved = cost - self._reserved, cost
        try:
            await self._budget._pool.execute(_SETTLE, self._budget.scope, self._month, delta)
        except Exception as e:  # noqa: BLE001 - the higher amount stays counted
            logger.warning(f"Real cost of {self._budget.scope} not written: {e}")


class MonthlyBudget:
    def __init__(self, pool, scope: str, limit: float):
        self._pool = pool  # replaced by Gateway.rebind()
        self.scope, self.limit = scope, limit

    async def reserve(self, highest_cost: float) -> Spending:
        """Raises ``BudgetExceededError`` when this much is not left."""
        month = datetime.now(timezone.utc).strftime("%Y-%m")
        spent: Optional[float] = None
        if highest_cost <= self.limit:
            try:
                spent = await self._pool.fetchval(
                    _RESERVE, self.scope, month, highest_cost, self.limit)
            except Exception as e:  # noqa: BLE001 - unknown spending: no call
                logger.error(f"Spending of {self.scope} unreadable, call refused: {e}")
        if spent is None:
            raise BudgetExceededError(self.scope, self.limit)
        return Spending(self, month, highest_cost)
