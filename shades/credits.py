"""Pay-as-you-go credits (PLAN §14.5, P2-19) — the bot's half only.

Imported on first use (RAM budget): never at the import of the service, the
gate, the config or a cog. **Off by default**: nothing here runs unless
``SHADES_CREDITS_ENABLED`` is true **and** ``SHADES_CREDITS_RATE`` (credits per
provider micro-dollar, a positive decimal — the public price, a product
decision not taken yet) is set. No live default charges anything.

Principle (§14.5):

- The free (or premium) budget goes first. A server pays only when its free
  usage tier is worse than the tier of the quality level it chose
  (``economy`` → 3, ``balanced`` → 2, ``maximum`` → 1, :data:`QUALITY_TIERS`);
  the turn then runs at that tier on credits.
- **Reserve, then settle** (atomic Lua, like ``gateway/hardlimit.py``): before
  the turn the worst case (:data:`MAX_PAID_CALLS` calls bounded by the turn
  entry's prices, ``max_output_tokens`` and :data:`INPUT_BOUND_TOKENS`) is
  reserved against the balance **and** the day / month caps; after the turn
  the reservation is replaced by the real cost (never more than reserved —
  Moddy absorbs any excess), a failed turn costs nothing.
- Billed: the billable roles of the turn (:data:`BILLABLE_ROLES` — turn,
  actions inside it, memory extraction, summaries, joke adaptation). Never
  billed: moderation, judge, guardrails, the gate, triggers' replies, local
  filters, initiatives, a server's own key (``cost_micros == 0``).
- The append-only ledger ``shade_usage_ledger`` is the truth; the Redis
  balance is a cache rebuilt / verified from it (:func:`rebuild`,
  :func:`verify_all`) and expires on its own (:data:`CACHE_TTL_S`) when the
  verification stops.
- **Fails closed**: no Redis, a Redis error, no cached account or balance,
  a ledger write that failed (hold), an invalid rate → no paid turn, the
  server stays on its free behaviour. Never an unbounded spend, never an
  exception into the turn.
- Alerts to the payer at 50 / 80 / 100 % of each cap and when the balance is
  low, once per threshold and period, through ``bot.notifications``.

Units: ``*_micros`` are credit micro-units (1 credit = 1,000,000) except
``provider_cost_micros`` (micro-dollars, the gateway's measure).
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from fractions import Fraction
from typing import Any, Dict, Optional

logger = logging.getLogger("moddy.shades.credits")

ENABLED_ENV = "SHADES_CREDITS_ENABLED"
RATE_ENV = "SHADES_CREDITS_RATE"

QUALITY_TIERS = {"economy": 3, "balanced": 2, "maximum": 1}
DEFAULT_QUALITY = "balanced"
#: Roles paid by credits inside a paid turn. Safety roles and the gate never.
BILLABLE_ROLES = frozenset({"turn", "memory_extract", "summary", "joke_adapt"})
#: Usage shown on /config for each billable role.
USAGE_OF_ROLE = {"turn": "conversation", "memory_extract": "memory", "summary": "summary",
                 "joke_adapt": "jokes"}
USAGES = ("conversation", "memory", "summary", "jokes")

#: Worst case of one turn: the brain's 6 iterations + 1 regeneration + 1 more.
MAX_PAID_CALLS = 8
#: Input tokens bound per call (context budget + system prompt, with margin).
INPUT_BOUND_TOKENS = 16_000
#: Redis cache lifetime: the hourly verification refreshes it; stale = closed.
CACHE_TTL_S = 3 * 3600
#: A reservation never outlives a turn by much (a crashed process frees it).
RESERVED_TTL_S = 600
#: No paid turn for this long after a ledger write failed.
HOLD_TTL_S = 600
#: One rebuild per server and minute at most when the cache is missing.
REBUILD_THROTTLE_S = 60
ALERT_THRESHOLDS = (50, 80, 100)
DAY_TTL_S = 2 * 86400
MONTH_TTL_S = 33 * 86400


# ------------------------------------------------------------------ settings

def enabled() -> bool:
    """The switch (env, default off) and a valid rate."""
    raw = os.environ.get(ENABLED_ENV, "").strip().lower()
    return raw in ("1", "true", "yes", "on") and rate() is not None


def rate() -> Optional[Fraction]:
    """Credits per provider micro-dollar; None when unset / invalid (= off)."""
    raw = os.environ.get(RATE_ENV, "").strip()
    if not raw:
        return None
    try:
        dec = Decimal(raw)
    except InvalidOperation:
        return None
    if not dec.is_finite() or dec <= 0:
        return None
    return Fraction(dec)


def to_credits(provider_micros: int, r: Fraction) -> int:
    """Provider micro-dollars → credit micro-units, rounded up."""
    value = Fraction(max(0, int(provider_micros))) * r
    return -(-value.numerator // value.denominator)


def quality_tier(quality: Optional[str]) -> int:
    return QUALITY_TIERS.get(str(quality or ""), QUALITY_TIERS[DEFAULT_QUALITY])


def day_id(now: Optional[datetime] = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y%m%d")


def month_id(now: Optional[datetime] = None) -> str:
    return (now or datetime.now(timezone.utc)).strftime("%Y%m")


# ---------------------------------------------------------------- Redis keys

def _k(guild_id: int, name: str) -> str:
    return f"shades:credits:{guild_id}:{name}"


def balance_key(guild_id: int) -> str:
    return _k(guild_id, "balance")


def reserved_key(guild_id: int) -> str:
    return _k(guild_id, "reserved")


def account_key(guild_id: int) -> str:
    return _k(guild_id, "account")


def hold_key(guild_id: int) -> str:
    return _k(guild_id, "hold")


def spent_day_key(guild_id: int, day: str) -> str:
    return _k(guild_id, f"spent:d:{day}")


def spent_month_key(guild_id: int, month: str) -> str:
    return _k(guild_id, f"spent:m:{month}")


def alert_key(guild_id: int, scope: str, period: str, pct: int) -> str:
    return _k(guild_id, f"alert:{scope}:{period}:{pct}")


def low_alert_key(guild_id: int) -> str:
    return _k(guild_id, "alert:low")


def rebuild_key(guild_id: int) -> str:
    return _k(guild_id, "rebuild")


# --------------------------------------------------------------- Lua scripts

#: KEYS balance, reserved, spent_day, spent_month; ARGV amount, cap_day,
#: cap_month (-1 = none), reserved ttl. 1 = reserved; -9 = no cached balance;
#: -1 = balance; -2 = day cap; -3 = month cap.
RESERVE_LUA = """
local bal = redis.call('GET', KEYS[1])
if not bal then return -9 end
bal = tonumber(bal)
local res = tonumber(redis.call('GET', KEYS[2]) or '0')
local d = tonumber(redis.call('GET', KEYS[3]) or '0')
local m = tonumber(redis.call('GET', KEYS[4]) or '0')
local amount = tonumber(ARGV[1])
local capd = tonumber(ARGV[2])
local capm = tonumber(ARGV[3])
if amount <= 0 or bal - res < amount then return -1 end
if capd >= 0 and d + res + amount > capd then return -2 end
if capm >= 0 and m + res + amount > capm then return -3 end
redis.call('INCRBY', KEYS[2], amount)
redis.call('EXPIRE', KEYS[2], tonumber(ARGV[4]))
return 1
"""

#: KEYS as above; ARGV reserved amount, cost, day ttl, month ttl. Returns the
#: amount debited from the cached balance (never below 0).
SETTLE_LUA = """
local left = redis.call('DECRBY', KEYS[2], tonumber(ARGV[1]))
if left < 0 then redis.call('SET', KEYS[2], 0) end
local cost = tonumber(ARGV[2])
if cost <= 0 then return 0 end
local bal = tonumber(redis.call('GET', KEYS[1]) or '0')
if cost > bal then cost = bal end
if cost > 0 then redis.call('DECRBY', KEYS[1], cost) end
redis.call('INCRBY', KEYS[3], tonumber(ARGV[2]))
redis.call('EXPIRE', KEYS[3], tonumber(ARGV[3]))
redis.call('INCRBY', KEYS[4], tonumber(ARGV[2]))
redis.call('EXPIRE', KEYS[4], tonumber(ARGV[4]))
return cost
"""


def apply_reserve(values: Dict[str, Any], keys, amount: int, cap_day: int,
                  cap_month: int) -> int:
    """Python mirror of :data:`RESERVE_LUA` (tests, fake Redis)."""
    if keys[0] not in values:
        return -9
    bal, res = int(values[keys[0]]), int(values.get(keys[1], 0))
    d, m = int(values.get(keys[2], 0)), int(values.get(keys[3], 0))
    if amount <= 0 or bal - res < amount:
        return -1
    if cap_day >= 0 and d + res + amount > cap_day:
        return -2
    if cap_month >= 0 and m + res + amount > cap_month:
        return -3
    values[keys[1]] = res + amount
    return 1


def apply_settle(values: Dict[str, Any], keys, amount: int, cost: int) -> int:
    """Python mirror of :data:`SETTLE_LUA`."""
    values[keys[1]] = max(0, int(values.get(keys[1], 0)) - amount)
    if cost <= 0:
        return 0
    bal = int(values.get(keys[0], 0))
    debit = min(cost, bal)
    if debit > 0:
        values[keys[0]] = bal - debit
    values[keys[2]] = int(values.get(keys[2], 0)) + cost
    values[keys[3]] = int(values.get(keys[3], 0)) + cost
    return debit


# --------------------------------------------------------------------- meter

@dataclass
class Meter:
    """The paid turn in progress (``gateway.clients.llm.CREDIT_METER``)."""

    guild_id: int
    tier: int
    max_calls: int = MAX_PAID_CALLS
    issued: int = 0
    provider_cost: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    model: Optional[str] = None
    by_role: Dict[str, int] = field(default_factory=dict)
    #: Set at settlement: background tasks spawned during the turn copied the
    #: context variable; their later calls are free (not charged, not lost).
    closed: bool = False

    def tier_for(self, role: str, guild_id: Optional[int]) -> Optional[int]:
        """The paid tier for this call, or None (free resolution, not charged)."""
        if self.closed or guild_id != self.guild_id or role not in BILLABLE_ROLES:
            return None
        if self.issued >= self.max_calls:
            return None   # the reservation is used up: Moddy's free tier
        self.issued += 1
        return self.tier

    def charge(self, role: str, guild_id: Optional[int], tier: int, model: str, usage,
               cost_micros: int) -> bool:
        """Record a served call of the paid turn; False = not paid by credits."""
        if (self.closed or guild_id != self.guild_id or role not in BILLABLE_ROLES
                or tier != self.tier):
            return False
        cost = max(0, int(cost_micros))
        self.provider_cost += cost
        self.tokens_in += int(getattr(usage, "input_tokens", 0) or 0)
        self.tokens_out += int(getattr(usage, "output_tokens", 0) or 0)
        self.model = model
        self.by_role[role] = self.by_role.get(role, 0) + cost
        return True


@dataclass
class Account:
    """Cached snapshot of ``guild_credit_accounts`` (written by :func:`rebuild`)."""

    guild_id: int
    payer_user_id: int
    quality: str = DEFAULT_QUALITY
    daily_cap: Optional[int] = None
    monthly_cap: Optional[int] = None
    low_balance: Optional[int] = None

    def dumps(self) -> str:
        return json.dumps({"payer": self.payer_user_id, "quality": self.quality,
                           "day": self.daily_cap, "month": self.monthly_cap,
                           "low": self.low_balance})

    @classmethod
    def loads(cls, guild_id: int, raw) -> Optional["Account"]:
        try:
            data = json.loads(raw)
            return cls(guild_id, int(data["payer"]), str(data.get("quality") or DEFAULT_QUALITY),
                       _opt_int(data.get("day")), _opt_int(data.get("month")),
                       _opt_int(data.get("low")))
        except Exception:  # noqa: BLE001 - unreadable snapshot = no account (closed)
            return None


def _opt_int(value) -> Optional[int]:
    if value is None:
        return None
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return None


@dataclass
class Reservation:
    guild_id: int
    tier: int
    amount: int
    day: str
    month: str
    account: Account
    meter: Meter
    rate: Fraction
    turn_id: Optional[str] = None
    charged: int = 0

    def record(self) -> Dict[str, Any]:
        return {"paid": True, "tier": self.tier, "reserved": self.amount}


def _keys(guild_id: int, day: str, month: str):
    return [balance_key(guild_id), reserved_key(guild_id), spent_day_key(guild_id, day),
            spent_month_key(guild_id, month)]


def _cap(value: Optional[int]) -> int:
    return -1 if value is None else int(value)


async def turn_bound(llm, tier: int) -> Optional[int]:
    """Worst case of a paid turn in provider micro-dollars, None if unknown."""
    try:
        catalog = await llm.catalog()
        entry = catalog.resolve("turn", tier)
    except Exception:  # noqa: BLE001
        return None
    price_in = max(entry.price_in_micros, entry.price_cached_in_micros)
    if price_in <= 0 or entry.price_out_micros <= 0:
        return None
    per_call = (-(-INPUT_BOUND_TOKENS * price_in // 1_000_000)
                - (-entry.max_output_tokens * entry.price_out_micros // 1_000_000))
    return per_call * MAX_PAID_CALLS


async def _account(redis, guild_id: int) -> Optional[Account]:
    raw = await redis.get(account_key(guild_id))
    return Account.loads(guild_id, raw) if raw else None


async def paid_tier(redis, guild_id: int, free_tier: Optional[int]) -> Optional[int]:
    """The tier credits would buy now (a hint for the gate), or None. Never raises."""
    if free_tier is None or redis is None or not enabled():
        return None
    try:
        account = await _account(redis, guild_id)
        if account is None or await redis.get(hold_key(guild_id)):
            return None
        target = quality_tier(account.quality)
        bal = await redis.get(balance_key(guild_id))
        if target >= free_tier or not bal or int(bal) <= 0:
            return None
        return target
    except Exception:  # noqa: BLE001
        return None


async def reserve_turn(bot, redis, llm, guild_id: int, free_tier: Optional[int], *,
                       turn_id: Optional[str] = None) -> Optional[Reservation]:
    """Reserve a paid turn, or None (free behaviour). Never raises; fails closed."""
    if free_tier is None or redis is None or llm is None:
        return None
    r = rate()
    if r is None or not enabled():
        return None
    try:
        account = await _account(redis, guild_id)
        if account is None:
            _schedule_rebuild(bot, redis, guild_id)
            return None
        if await redis.get(hold_key(guild_id)):
            return None
        target = quality_tier(account.quality)
        if target >= free_tier:
            return None   # the free (or premium) budget still covers this quality
        bound = await turn_bound(llm, target)
        if not bound:
            return None
        amount = to_credits(bound, r)
        now = datetime.now(timezone.utc)
        day, month = day_id(now), month_id(now)
        code = await redis.eval(RESERVE_LUA, 4, *_keys(guild_id, day, month), amount,
                                _cap(account.daily_cap), _cap(account.monthly_cap),
                                RESERVED_TTL_S)
    except Exception as exc:  # noqa: BLE001 - money fails closed
        logger.warning("credits reservation unavailable for guild %s: %s", guild_id,
                       type(exc).__name__)
        return None
    if int(code) == -9:
        _schedule_rebuild(bot, redis, guild_id)
        return None
    if int(code) != 1:
        _spawn(bot, check_alerts(bot, redis, guild_id, account, reached=int(code)),
               f"shades-credits-alert-{guild_id}")
        return None
    return Reservation(guild_id, target, amount, day, month, account,
                       Meter(guild_id, target), r, turn_id)


async def settle(bot, redis, res: Reservation) -> int:
    """Replace the reservation by the real cost; write the ledger. Never raises."""
    res.meter.closed = True
    cost = min(to_credits(res.meter.provider_cost, res.rate), res.amount)
    if to_credits(res.meter.provider_cost, res.rate) > res.amount:
        logger.error("credits: paid turn of guild %s cost more than reserved; Moddy absorbs "
                     "the excess", res.guild_id)
    try:
        await redis.eval(SETTLE_LUA, 4, *_keys(res.guild_id, res.day, res.month), res.amount,
                         cost, DAY_TTL_S, MONTH_TTL_S)
    except Exception as exc:  # noqa: BLE001 - the ledger below stays the truth
        logger.error("credits settlement failed in Redis for guild %s: %s", res.guild_id,
                     type(exc).__name__)
        await _hold(redis, res.guild_id)
    res.charged = cost
    if cost <= 0:
        return 0
    repo = _repo(bot)
    written = False
    if repo is not None:
        usage = {USAGE_OF_ROLE.get(role, "conversation"): to_credits(c, res.rate)
                 for role, c in res.meter.by_role.items() if c > 0}
        for _ in range(2):
            try:
                await repo.append_debit(guild_id=res.guild_id, credits_micros=cost,
                                        provider_cost_micros=res.meter.provider_cost,
                                        turn_id=res.turn_id, model=res.meter.model,
                                        tokens_in=res.meter.tokens_in,
                                        tokens_out=res.meter.tokens_out, usage=usage)
                written = True
                break
            except Exception as exc:  # noqa: BLE001
                logger.error("credits ledger write failed for guild %s: %s", res.guild_id,
                             type(exc).__name__)
    if not written:
        # Redis was debited but the truth was not: no more paid turns until the
        # next verification (which gives the credits back from the ledger).
        await _hold(redis, res.guild_id)
    _spawn(bot, check_alerts(bot, redis, res.guild_id, res.account),
           f"shades-credits-alert-{res.guild_id}")
    return cost


async def _hold(redis, guild_id: int) -> None:
    try:
        await redis.set(hold_key(guild_id), "1", ex=HOLD_TTL_S)
    except Exception:  # noqa: BLE001 - without Redis nothing is paid anyway
        pass


def _repo(bot):
    db = getattr(bot, "db", None)
    try:
        return getattr(db, "credits", None) if db is not None else None
    except Exception:  # noqa: BLE001
        return None


def _spawn(bot, coro, name: str) -> None:
    spawn = getattr(bot, "spawn", None)
    if spawn is None:
        from utils import background
        spawn = background.spawn
    try:
        spawn(coro, name=name)
    except Exception:  # noqa: BLE001
        coro.close()


def _schedule_rebuild(bot, redis, guild_id: int) -> None:
    async def run():
        try:
            if await redis.set(rebuild_key(guild_id), "1", ex=REBUILD_THROTTLE_S, nx=True):
                await rebuild(bot, redis, guild_id)
        except Exception as exc:  # noqa: BLE001
            logger.debug("credits rebuild for guild %s failed: %s", guild_id, exc)
    _spawn(bot, run(), f"shades-credits-rebuild-{guild_id}")


# ------------------------------------------------------------ ledger / cache

async def rebuild(bot, redis, guild_id: int) -> Optional[int]:
    """Cache := ledger (balance, this day / month's debits, account snapshot).

    Returns the balance, or None (no active account: cache removed, closed)."""
    repo = _repo(bot)
    if repo is None or redis is None:
        return None
    row = await repo.get_account(guild_id)
    if row is None or row.get("status") != "active":
        await redis.delete(account_key(guild_id), balance_key(guild_id))
        return None
    now = datetime.now(timezone.utc)
    totals = await repo.totals(guild_id, now=now)
    balance = max(0, int(totals["balance"]))
    account = Account(guild_id, int(row["payer_user_id"]), str(row.get("quality") or
                                                                DEFAULT_QUALITY),
                      _opt_int(row.get("daily_cap_micros")),
                      _opt_int(row.get("monthly_cap_micros")),
                      _opt_int(row.get("low_balance_micros")))
    await redis.set(balance_key(guild_id), balance, ex=CACHE_TTL_S)
    await redis.set(spent_day_key(guild_id, day_id(now)), int(totals["day"]), ex=DAY_TTL_S)
    await redis.set(spent_month_key(guild_id, month_id(now)), int(totals["month"]),
                    ex=MONTH_TTL_S)
    await redis.set(account_key(guild_id), account.dumps(), ex=CACHE_TTL_S)
    try:
        await repo.set_reference_balance(guild_id, balance)
    except Exception as exc:  # noqa: BLE001 - the reference column is informative
        logger.debug("credits reference balance not written for %s: %s", guild_id, exc)
    return balance


async def verify(bot, redis, guild_id: int) -> Dict[str, Any]:
    """Compare the cached balance with the ledger, then rebuild. Never raises."""
    try:
        cached = await redis.get(balance_key(guild_id))
        truth = await rebuild(bot, redis, guild_id)
    except Exception as exc:  # noqa: BLE001 - one server costs that server only
        logger.warning("credits verification failed for guild %s: %s", guild_id,
                       type(exc).__name__)
        return {"ok": False}
    drift = None if cached is None or truth is None else int(cached) - truth
    if drift:
        logger.warning("credits: cached balance of guild %s drifted by %d (ledger wins)",
                       guild_id, drift)
    return {"ok": True, "balance": truth, "drift": drift}


async def verify_all(bot) -> int:
    """Hourly: every active account of a Shades server. Returns how many were checked."""
    if not enabled():
        return 0
    repo, redis = _repo(bot), getattr(bot, "redis", None)
    if repo is None or redis is None:
        return 0
    from modules.shades import cached_settings
    count = 0
    for guild_id in await repo.active_guilds():
        try:
            if cached_settings(bot, guild_id) is None:
                continue
        except Exception:  # noqa: BLE001
            continue
        await verify(bot, redis, guild_id)
        count += 1
    return count


async def handle_event(bot, data: Dict[str, Any]) -> str:
    """Backend → bot (``moddy:subscription:updates``, see SHADES_CREDITS.md).

    ``shades_credits_topup``: the top-up row is recorded if missing (idempotent
    on ``external_id``), then the cache is rebuilt and the low-balance alert
    re-armed. ``shades_credits_account``: the account changed, rebuild.
    Returns a short status (tests). Never raises."""
    if not enabled():
        return "disabled"
    try:
        guild_id = int(data.get("guild_id"))
    except (TypeError, ValueError):
        return "invalid"
    redis, repo = getattr(bot, "redis", None), _repo(bot)
    if redis is None or repo is None:
        return "unavailable"
    try:
        if data.get("type") == "shades_credits_topup":
            amount = int(data.get("credits_micros"))
            external_id = str(data.get("external_id") or "").strip()
            if amount <= 0 or not external_id:
                return "invalid"
            await repo.append_topup(guild_id=guild_id, credits_micros=amount,
                                    external_id=external_id,
                                    payer_user_id=_opt_int(data.get("user_id")))
            await redis.delete(low_alert_key(guild_id))
        await rebuild(bot, redis, guild_id)
        return "ok"
    except Exception as exc:  # noqa: BLE001
        logger.warning("credits event for guild %s failed: %s", guild_id, type(exc).__name__)
        return "error"


# -------------------------------------------------------------------- alerts

def crossed(spent: int, cap: Optional[int]) -> list:
    """Thresholds (percent) reached by ``spent`` against ``cap``."""
    if cap is None or cap <= 0:
        return []
    return [p for p in ALERT_THRESHOLDS if spent * 100 >= p * cap]


async def check_alerts(bot, redis, guild_id: int, account: Account, *,
                       reached: Optional[int] = None) -> list:
    """Send each due alert once (``SET NX`` per threshold and period). Never raises."""
    sent = []
    try:
        now = datetime.now(timezone.utc)
        day, month = day_id(now), month_id(now)
        values = await redis.mget([spent_day_key(guild_id, day),
                                   spent_month_key(guild_id, month), balance_key(guild_id)])
        spent_d, spent_m = int(values[0] or 0), int(values[1] or 0)
        due = [("day", day, p) for p in crossed(spent_d, account.daily_cap)]
        due += [("month", month, p) for p in crossed(spent_m, account.monthly_cap)]
        if reached == -2 and account.daily_cap is not None:
            due.append(("day", day, 100))
        if reached == -3 and account.monthly_cap is not None:
            due.append(("month", month, 100))
        for scope, period, pct in dict.fromkeys(due):
            if await redis.set(alert_key(guild_id, scope, period, pct), "1",
                               ex=MONTH_TTL_S, nx=True):
                await notify(bot, account, f"cap_{scope}", pct=pct)
                sent.append(f"{scope}:{pct}")
        balance = values[2]
        low = account.low_balance
        if (low is not None and balance is not None and int(balance) <= low) or reached == -1:
            if await redis.set(low_alert_key(guild_id), "1", ex=MONTH_TTL_S, nx=True):
                await notify(bot, account, "low")
                sent.append("low")
    except Exception as exc:  # noqa: BLE001
        logger.debug("credits alerts for guild %s failed: %s", guild_id, exc)
    return sent


async def notify(bot, account: Account, kind: str, *, pct: int = 0) -> bool:
    """One DM to the payer (rule 11). Never raises."""
    try:
        from notifications.models import NotificationContent, NotificationSource
        from utils.guild_language import guild_locale
        from utils.i18n import t

        notifications = getattr(bot, "notifications", None)
        guild = bot.get_guild(account.guild_id) if hasattr(bot, "get_guild") else None
        if notifications is None or guild is None:
            return False
        payer = bot.get_user(account.payer_user_id) or await bot.fetch_user(
            account.payer_user_id)
        locale = await guild_locale(bot, guild)
        content = NotificationContent(
            title=t("shades.credits.alert.title", locale=locale),
            body=t(f"shades.credits.alert.{kind}", locale=locale, pct="{pct}"),
            footer=t("shades.credits.alert.footer", locale=locale),
            template_id=f"shades.credits.{kind}")
        sent = await notifications.send_dm(
            payer, content=content,
            source=NotificationSource.service_guild("shades", account.guild_id),
            variables={"guild": guild.name, "pct": str(pct)}, locale=locale)
        return bool(getattr(sent, "delivered", False))
    except Exception as exc:  # noqa: BLE001 - a lost alert never breaks a turn
        logger.warning("credits alert for guild %s failed: %s", account.guild_id,
                       type(exc).__name__)
        return False


# -------------------------------------------------------------------- /config

async def overview(bot, guild_id: int) -> Optional[Dict[str, Any]]:
    """What the /config screen shows; None when unreadable. Never raises."""
    repo = _repo(bot)
    if repo is None:
        return None
    try:
        row = await repo.get_account(guild_id)
        if row is None:
            return {"account": None}
        totals = await repo.totals(guild_id)
        return {"account": row, "balance": max(0, int(totals["balance"])),
                "day": int(totals["day"]), "month": int(totals["month"]),
                "per_day": await repo.per_day(guild_id, days=7),
                "per_usage": await repo.per_usage(guild_id, days=30),
                "average": await repo.average_debit(guild_id, days=30)}
    except Exception as exc:  # noqa: BLE001
        logger.debug("credits overview for guild %s failed: %s", guild_id, exc)
        return None
