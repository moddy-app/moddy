"""Usage tiers: degrade quality instead of cutting (PLAN §5.4).

Pure part: ``compute_tier`` / ``global_pressure_level`` / ``apply_pressure``.
Redis part: ``BudgetTracker`` holds each server's daily spend in micro-dollars
and the global spend of the day, and remembers the last tier (for hysteresis).

| Tier | Name    | Server spend vs its daily budget |
|------|---------|----------------------------------|
| 1    | full    | < 60 %                           |
| 2    | economy | 60 - 85 %                        |
| 3    | sober   | 85 - 100 %                       |
| 4    | minimum | budget exceeded                  |
| 5    | pause   | hard cap (default 150 %)         |

Hysteresis: a server only climbs back to a better tier once its spend is
``hysteresis_pct`` points under that tier's threshold — no flapping when the
budget moves (premium bought, override) around a boundary.

Global pressure: when Moddy's total spend of the day passes a soft threshold,
non-premium servers drop one tier; past the global budget, premium servers too
(premium last). Global pressure never pushes anyone into *pause*: only a
server's own hard cap does that.

Days are UTC, exactly like the gateway's quota counters (``gateway/quota.py``):
the date is part of the key and keys expire after 48 h.

Redis missing or failing: tier 3 (sober), a warning, never an exception.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Optional

logger = logging.getLogger("moddy.gateway.llm.tiers")

TIER_FULL, TIER_ECONOMY, TIER_SOBER, TIER_MINIMUM, TIER_PAUSE = 1, 2, 3, 4, 5
# Tier used when the budget cannot be read (Redis down): prudent, not full.
FALLBACK_TIER = TIER_SOBER

# Lower bound (percent of the daily budget) at which each tier starts.
TIER_THRESHOLDS_PCT = ((TIER_ECONOMY, 60), (TIER_SOBER, 85), (TIER_MINIMUM, 100))
DEFAULT_HARD_CAP_PCT = 150
DEFAULT_HYSTERESIS_PCT = 5
DEFAULT_GLOBAL_SOFT_PCT = 80

KEY_TTL_SECONDS = 172_800  # 48 h, like the gateway quota counters


def _raw_tier(spent: int, budget: int, hard_cap_pct: int, shift_pct: int) -> int:
    """Tier for a spend, thresholds lowered by ``shift_pct`` points. Integer maths."""
    scaled = spent * 100
    if scaled >= (hard_cap_pct - shift_pct) * budget:
        return TIER_PAUSE
    tier = TIER_FULL
    for candidate, threshold in TIER_THRESHOLDS_PCT:
        if scaled >= (threshold - shift_pct) * budget:
            tier = candidate
    return tier


def compute_tier(
    spent_micros: int,
    budget_micros: int,
    previous_tier: Optional[int],
    global_pressure: int,
    *,
    hard_cap_pct: int = DEFAULT_HARD_CAP_PCT,
    hysteresis_pct: int = DEFAULT_HYSTERESIS_PCT,
) -> int:
    """Tier of a server for this call.

    ``global_pressure`` is 0 or 1 (already resolved for this server, see
    ``apply_pressure``). A budget of 0 or less means "no budget": tier 4.
    """
    spent = max(0, int(spent_micros))
    if budget_micros <= 0:
        tier = TIER_MINIMUM
    else:
        tier = _raw_tier(spent, budget_micros, hard_cap_pct, 0)
        if previous_tier is not None and tier < previous_tier:
            # Climbing back: only as far as the stricter thresholds allow,
            # never worse than the raw tier, never better than before.
            strict = _raw_tier(spent, budget_micros, hard_cap_pct, hysteresis_pct)
            tier = max(tier, min(previous_tier, strict))
    if global_pressure and tier < TIER_MINIMUM:
        tier += 1
    return tier


def global_pressure_level(
    global_spent_micros: int,
    global_budget_micros: int,
    *,
    soft_pct: int = DEFAULT_GLOBAL_SOFT_PCT,
) -> int:
    """0 = none, 1 = soft (free servers drop a tier), 2 = hard (everyone drops).

    A global budget of 0 or less disables global pressure.
    """
    if global_budget_micros <= 0:
        return 0
    scaled = max(0, int(global_spent_micros)) * 100
    if scaled >= 100 * global_budget_micros:
        return 2
    if scaled >= soft_pct * global_budget_micros:
        return 1
    return 0


def apply_pressure(level: int, premium: bool) -> int:
    """Whether this server drops a tier under global pressure (premium last)."""
    if level >= 2:
        return 1
    if level == 1 and not premium:
        return 1
    return 0


@dataclass(frozen=True)
class TierState:
    tier: int
    spent_micros: int
    budget_micros: int
    global_pressure: int      # level 0/1/2, before premium is taken into account
    premium: bool
    degraded_reason: Optional[str] = None  # "redis_unavailable" when the fallback tier is used
    forced: bool = False      # set by the team (/dev shades tier), expires on its own


def _today() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d")


def budget_key(guild_id: int | str, day: str) -> str:
    return f"shades:budget:{guild_id}:{day}"


def global_budget_key(day: str) -> str:
    return f"shades:budget:global:{day}"


def force_key(guild_id: int | str) -> str:
    """A tier forced by the team (``/dev shades tier``), with its own expiry."""
    return f"shades:tier_force:{guild_id}"


#: Longest a forced tier may last (it always expires).
MAX_FORCE_SECONDS = 7 * 86400


def tier_key(guild_id: int | str, day: str) -> str:
    return f"shades:tier:{guild_id}:{day}"


def _to_int(value) -> int:
    try:
        return int(value) if value is not None else 0
    except (TypeError, ValueError):
        return 0


class BudgetTracker:
    """Daily spend per server + global, and the remembered tier (Redis)."""

    def __init__(
        self,
        redis,
        *,
        free_budget_micros: int,
        premium_budget_micros: int,
        global_budget_micros: int,
        hard_cap_pct: int = DEFAULT_HARD_CAP_PCT,
        hysteresis_pct: int = DEFAULT_HYSTERESIS_PCT,
        global_soft_pct: int = DEFAULT_GLOBAL_SOFT_PCT,
        today=_today,
    ):
        self._redis = redis
        self.free_budget_micros = free_budget_micros
        self.premium_budget_micros = premium_budget_micros
        self.global_budget_micros = global_budget_micros
        self.hard_cap_pct = hard_cap_pct
        self.hysteresis_pct = hysteresis_pct
        self.global_soft_pct = global_soft_pct
        self._today = today

    def set_redis(self, redis) -> None:
        self._redis = redis

    def budget_for(self, premium: bool) -> int:
        return self.premium_budget_micros if premium else self.free_budget_micros

    async def current(self, guild_id: Optional[int], *, premium: bool = False) -> TierState:
        """Tier of a server right now. Never raises."""
        budget = self.budget_for(premium)
        if self._redis is None:
            logger.warning("LLM budget: Redis unavailable, using the prudent tier %d",
                           FALLBACK_TIER)
            return TierState(FALLBACK_TIER, 0, budget, 0, premium, "redis_unavailable")
        day = self._today()
        try:
            if guild_id is None:
                values = await self._redis.mget([global_budget_key(day)])
                spent, previous, global_spent = 0, None, _to_int(values[0])
            else:
                values = await self._redis.mget(
                    [budget_key(guild_id, day), tier_key(guild_id, day), global_budget_key(day),
                     force_key(guild_id)]
                )
                spent = _to_int(values[0])
                previous = _to_int(values[1]) or None
                global_spent = _to_int(values[2])
                forced = _to_int(values[3]) if len(values) > 3 else 0
                if TIER_FULL <= forced <= TIER_PAUSE:
                    return TierState(forced, spent, budget, 0, premium, forced=True)
        except Exception as exc:
            logger.warning("LLM budget unreadable (Redis error: %s) — prudent tier %d",
                           exc, FALLBACK_TIER)
            return TierState(FALLBACK_TIER, 0, budget, 0, premium, "redis_unavailable")

        level = global_pressure_level(global_spent, self.global_budget_micros,
                                      soft_pct=self.global_soft_pct)
        pressure = apply_pressure(level, premium)
        if guild_id is None:
            # Calls outside a server only follow the global pressure.
            tier = TIER_FULL + pressure
            return TierState(tier, 0, budget, level, premium)

        tier = compute_tier(spent, budget, previous, pressure,
                            hard_cap_pct=self.hard_cap_pct,
                            hysteresis_pct=self.hysteresis_pct)
        if tier != previous:
            try:
                await self._redis.set(tier_key(guild_id, day), tier, ex=KEY_TTL_SECONDS)
            except Exception as exc:
                logger.debug("LLM tier not remembered for guild %s: %s", guild_id, exc)
        return TierState(tier, spent, budget, level, premium)

    async def force(self, guild_id: int, tier: Optional[int], ttl_seconds: int) -> bool:
        """Force ``tier`` for ``ttl_seconds`` (capped), or clear it (``tier=None``)."""
        if self._redis is None:
            return False
        try:
            if tier is None:
                await self._redis.delete(force_key(guild_id))
            else:
                tier = min(max(int(tier), TIER_FULL), TIER_PAUSE)
                ttl = min(max(int(ttl_seconds), 60), MAX_FORCE_SECONDS)
                await self._redis.set(force_key(guild_id), tier, ex=ttl)
            return True
        except Exception as exc:
            logger.warning("LLM tier force failed for guild %s: %s", guild_id, exc)
            return False

    async def forced_ttl(self, guild_id: int) -> Optional[int]:
        """Seconds left on a forced tier, None when none (or unreadable)."""
        if self._redis is None:
            return None
        try:
            ttl = await self._redis.ttl(force_key(guild_id))
        except Exception:
            return None
        return int(ttl) if ttl is not None and int(ttl) > 0 else None

    async def add_spend(self, guild_id: Optional[int], cost_micros: int) -> None:
        """Add a call's cost to the server's day and the global day. Never raises."""
        if cost_micros <= 0 or self._redis is None:
            return
        day = self._today()
        try:
            pipe = self._redis.pipeline()
            if guild_id is not None:
                pipe.incrby(budget_key(guild_id, day), cost_micros)
                pipe.expire(budget_key(guild_id, day), KEY_TTL_SECONDS)
            pipe.incrby(global_budget_key(day), cost_micros)
            pipe.expire(global_budget_key(day), KEY_TTL_SECONDS)
            await pipe.execute()
        except Exception as exc:
            logger.warning("LLM spend of %d µ$ not recorded (guild %s): %s",
                           cost_micros, guild_id, exc)
