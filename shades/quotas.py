"""Server quotas: how members share the shade (PLAN §5.4 "Quotas fixés par le serveur", P2-17).

Imported on first use only (RAM budget): ``services/shades_service.py`` imports
it when the guild's cached config holds the Shades module.

- **Config** ``member_quotas`` (:func:`parse`, :func:`from_config`): ``period``
  (``day`` | ``hour``), ``default_per_member`` (None = no limit),
  ``per_member_by_role`` / ``role_caps`` / ``role_pools`` (``{role_id: n}``),
  ``exempt_roles`` (empty = the commanders) and ``timezone`` (IANA, the
  server's midnight; ``UTC`` by default — Moddy has no server time zone yet).
  Absent key = the plan's defaults (30 exchanges a day per member).
- **Combination rule** (:func:`combine`, pure): the most generous individual
  role limit replaces the default; a cap (``role_caps``, 0 = cut) always wins;
  every shared pool of the member's roles applies too; exempted members
  (owner, exempt roles or commanders) have no server quota.
- **Atomic reservation** (:func:`reserve`, :data:`RESERVE_LUA`): one script
  checks every counter and increments them all, or none. :func:`release`
  gives the reservation back (a turn that ended without answering).
  Counters ``shades:q:{guild}:m:{user}:{period}``,
  ``shades:q:{guild}:r:{role}:{period}`` and the server total
  ``shades:q:{guild}:t:{period}`` (the day's usage), expiring at the reset.
- **Redis error**: the same rule on a bounded in-process store
  (:data:`MEMORY_SIZE` counters): never an exception, never unlimited.
- **Limit reached**: one in-voice sentence per member and period
  (``shades:q:{guild}:n:{user}:{period}``, SET NX), then silence. Distress,
  reports and privacy requests always pass (:func:`is_exception`).
- **"How many left?"**: action ``quota.left`` (READ) → :func:`left_action`.
"""

from __future__ import annotations

import logging
import re
import time
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Dict, List, Mapping, Optional, Sequence, Tuple

logger = logging.getLogger("moddy.shades.quotas")

PERIODS = ("day", "hour")
DEFAULTS: Dict[str, Any] = {"period": "day", "default_per_member": 30,
                            "per_member_by_role": {}, "role_caps": {}, "role_pools": {},
                            "exempt_roles": [], "timezone": "UTC"}
MAX_LIMIT = 100_000
MAX_ROLES = 25
MEMORY_SIZE = 4096
TTL_MARGIN_S = 60
REDIS_TIMEOUT_S = 1.0
#: The outcomes of a turn that count as an exchange (the shade answered this member).
COUNTED = ("reply", "private")
#: Actions whose requests always pass a reached limit (reports, privacy, §9.7, CR-06).
EXCEPTION_ACTIONS = ("privacy.opt_out", "privacy.erase_my_data", "shades.report_to_team",
                     "shades.tell_staff")
_DIGITS = re.compile(r"^\d{1,20}$")


class QuotaError(ValueError):
    """Invalid ``member_quotas``; ``code`` → ``modules.shades.errors.<code>``."""

    def __init__(self, code: str = "invalid_member_quotas", **params):
        super().__init__(code)
        self.code = code
        self.params = params


@dataclass(frozen=True)
class Settings:
    period: str = "day"
    default_per_member: Optional[int] = 30
    per_member_by_role: Mapping[int, int] = field(default_factory=dict)
    role_caps: Mapping[int, int] = field(default_factory=dict)
    role_pools: Mapping[int, int] = field(default_factory=dict)
    exempt_roles: Tuple[int, ...] = ()
    timezone: str = "UTC"


@dataclass(frozen=True)
class Limits:
    """What applies to one member. ``individual`` None = no individual limit."""

    exempt: bool = False
    individual: Optional[int] = None
    pools: Tuple[Tuple[int, int], ...] = ()   # (role_id, shared limit)
    capped: bool = False                       # a restriction role decided ``individual``

    @property
    def unlimited(self) -> bool:
        return self.exempt or (self.individual is None and not self.pools)


# --------------------------------------------------------------------------- #
# Config
# --------------------------------------------------------------------------- #

def _count(value, *, allow_none: bool = False) -> Optional[int]:
    if value is None and allow_none:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_LIMIT:
        raise QuotaError()
    return value


def _role_map(raw) -> Dict[int, int]:
    if raw is None:
        return {}
    if not isinstance(raw, dict) or len(raw) > MAX_ROLES:
        raise QuotaError()
    out: Dict[int, int] = {}
    for key, value in raw.items():
        if not _DIGITS.match(str(key)):
            raise QuotaError()
        out[int(key)] = _count(value)
    return out


def _tz_ok(name: str) -> bool:
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(name)
        return True
    except Exception:  # noqa: BLE001
        return False


def parse(raw) -> Settings:
    """Validate a stored ``member_quotas``; raises :class:`QuotaError`."""
    if raw is None:
        return Settings()
    if not isinstance(raw, dict):
        raise QuotaError()
    merged = {**DEFAULTS, **raw}
    if merged["period"] not in PERIODS:
        raise QuotaError()
    tz = merged.get("timezone") or "UTC"
    if not isinstance(tz, str) or len(tz) > 64 or not _tz_ok(tz):
        raise QuotaError("invalid_timezone")
    exempt = merged.get("exempt_roles") or []
    if not isinstance(exempt, list) or len(exempt) > MAX_ROLES or not all(
            _DIGITS.match(str(r)) for r in exempt):
        raise QuotaError()
    return Settings(period=merged["period"],
                    default_per_member=_count(merged.get("default_per_member"), allow_none=True),
                    per_member_by_role=_role_map(merged.get("per_member_by_role")),
                    role_caps=_role_map(merged.get("role_caps")),
                    role_pools=_role_map(merged.get("role_pools")),
                    exempt_roles=tuple(int(r) for r in exempt), timezone=tz)


def to_storage(settings: Settings) -> Dict[str, Any]:
    return {"period": settings.period, "default_per_member": settings.default_per_member,
            "per_member_by_role": {str(k): v for k, v in settings.per_member_by_role.items()},
            "role_caps": {str(k): v for k, v in settings.role_caps.items()},
            "role_pools": {str(k): v for k, v in settings.role_pools.items()},
            "exempt_roles": [str(r) for r in settings.exempt_roles],
            "timezone": settings.timezone}


_PARSED: "OrderedDict[str, Settings]" = OrderedDict()


def from_config(cfg) -> Settings:
    """Settings from a ``ShadesConfig`` (``model_extra``) or a dict. Never raises:
    an invalid stored value falls back to the defaults (cannot be saved anyway)."""
    if isinstance(cfg, dict):
        raw = cfg.get("member_quotas")
    else:
        raw = (getattr(cfg, "model_extra", None) or {}).get("member_quotas")
    try:
        if raw is None:
            return Settings()
        import json
        key = json.dumps(raw, sort_keys=True, default=str)
        hit = _PARSED.get(key)
        if hit is None:
            hit = parse(raw)
            _PARSED[key] = hit
            while len(_PARSED) > 256:
                _PARSED.popitem(last=False)
        return hit
    except Exception:  # noqa: BLE001
        return Settings()


# --------------------------------------------------------------------------- #
# Combination rule (pure)
# --------------------------------------------------------------------------- #

def combine(settings: Settings, role_ids: Sequence[int], *, exempt: bool = False) -> Limits:
    """The limits of a member with ``role_ids`` (PLAN §5.4 "Règles de combinaison")."""
    if exempt:
        return Limits(exempt=True)
    roles = set(int(r) for r in role_ids)
    individual = settings.default_per_member
    own = [n for r, n in settings.per_member_by_role.items() if r in roles]
    if own:
        individual = max(own)                  # the most generous role limit
    caps = [n for r, n in settings.role_caps.items() if r in roles]
    capped = False
    if caps:
        cap = min(caps)
        if individual is None or cap <= individual:
            individual, capped = cap, True     # a restriction always wins
    pools = tuple(sorted((r, n) for r, n in settings.role_pools.items() if r in roles))
    return Limits(individual=individual, pools=pools, capped=capped)


def is_exempt(settings: Settings, member, guild, commanders: Optional[dict] = None) -> bool:
    """The owner, the chosen roles, or — none chosen — whoever may configure the shade."""
    if member is None:
        return False
    if getattr(member, "id", None) == getattr(guild, "owner_id", None):
        return True
    mine = {int(getattr(r, "id", r)) for r in (getattr(member, "roles", None) or ())}
    if settings.exempt_roles:
        return bool(mine & set(settings.exempt_roles))
    perms = getattr(member, "guild_permissions", None)
    if not (getattr(perms, "manage_guild", False) or getattr(perms, "administrator", False)):
        return False
    commanders = commanders if isinstance(commanders, dict) else {}
    roles = {int(r) for r in (commanders.get("roles") or []) if _DIGITS.match(str(r))}
    return not (commanders.get("mode") == "roles" and roles and not mine & roles)


# --------------------------------------------------------------------------- #
# Periods
# --------------------------------------------------------------------------- #

def _zone(tz: str):
    from zoneinfo import ZoneInfo
    try:
        return ZoneInfo(tz or "UTC")
    except Exception:  # noqa: BLE001
        return ZoneInfo("UTC")


def period_id(period: str, tz: str = "UTC", now: Optional[float] = None) -> str:
    local = datetime.fromtimestamp(time.time() if now is None else now, _zone(tz))
    return local.strftime("%Y%m%d%H" if period == "hour" else "%Y%m%d")


def seconds_left(period: str, tz: str = "UTC", now: Optional[float] = None) -> int:
    """Seconds until the reset (next local midnight, or the next hour)."""
    ts = time.time() if now is None else now
    zone = _zone(tz)
    local = datetime.fromtimestamp(ts, zone)
    if period == "hour":
        nxt = local.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    else:
        day = (local + timedelta(days=1)).date()
        nxt = datetime(day.year, day.month, day.day, tzinfo=zone)
    return max(1, int(nxt.timestamp() - ts))


def member_key(guild_id: int, user_id: int, period: str) -> str:
    return f"shades:q:{guild_id}:m:{user_id}:{period}"


def pool_key(guild_id: int, role_id: int, period: str) -> str:
    return f"shades:q:{guild_id}:r:{role_id}:{period}"


def total_key(guild_id: int, period: str) -> str:
    return f"shades:q:{guild_id}:t:{period}"


def notice_key(guild_id: int, user_id: int, period: str) -> str:
    return f"shades:q:{guild_id}:n:{user_id}:{period}"


# --------------------------------------------------------------------------- #
# Atomic reservation
# --------------------------------------------------------------------------- #

#: KEYS = counters; ARGV = amount, ttl (0 = keep), then one limit per key
#: (-1 = counted, never limiting). Returns 1, or -i for the first counter (1-based)
#: that would go over its limit (nothing is incremented then).
RESERVE_LUA = """
local amount = tonumber(ARGV[1])
local ttl = tonumber(ARGV[2])
for i = 1, #KEYS do
  local limit = tonumber(ARGV[i + 2])
  if limit >= 0 then
    local current = tonumber(redis.call('GET', KEYS[i]) or '0')
    if current + amount > limit then return -i end
  end
end
for i = 1, #KEYS do
  redis.call('INCRBY', KEYS[i], amount)
  if ttl > 0 then redis.call('EXPIRE', KEYS[i], ttl) end
end
return 1
"""

#: KEYS = counters; ARGV = amount. Never below 0.
RELEASE_LUA = """
for i = 1, #KEYS do
  local left = redis.call('DECRBY', KEYS[i], tonumber(ARGV[1]))
  if left < 0 then redis.call('SET', KEYS[i], 0, 'KEEPTTL') end
end
return 1
"""


def apply_reserve(values: Dict[str, int], keys: Sequence[str], limits: Sequence[int],
                  amount: int = 1) -> int:
    """:data:`RESERVE_LUA` in Python: the in-memory fallback and the tests' Redis."""
    for i, (key, limit) in enumerate(zip(keys, limits), start=1):
        if limit >= 0 and int(values.get(key, 0) or 0) + amount > limit:
            return -i
    for key in keys:
        values[key] = int(values.get(key, 0) or 0) + amount
    return 1


def apply_release(values: Dict[str, int], keys: Sequence[str], amount: int = 1) -> int:
    for key in keys:
        values[key] = max(0, int(values.get(key, 0) or 0) - amount)
    return 1


class _Memory(OrderedDict):
    """Bounded in-process counters (Redis error): oldest counters dropped first."""

    def __setitem__(self, key, value):
        super().__setitem__(key, value)
        self.move_to_end(key)
        while len(self) > MEMORY_SIZE:
            self.popitem(last=False)


_MEMORY = _Memory()


async def reserve(redis, keys: Sequence[str], limits: Sequence[int], *, ttl: int,
                  amount: int = 1) -> Tuple[int, bool]:
    """Check and increment every counter atomically. Returns ``(code, in_memory)``:
    1 = reserved, -i = the i-th counter is full. Redis error → in-process store."""
    import asyncio

    if redis is not None:
        try:
            code = await asyncio.wait_for(
                redis.eval(RESERVE_LUA, len(keys), *keys, amount, int(ttl), *limits),
                timeout=REDIS_TIMEOUT_S)
            return int(code), False
        except Exception as exc:  # noqa: BLE001 - fall back to the bounded memory store
            logger.debug("quota reserve fell back to memory: %s", exc)
    return apply_reserve(_MEMORY, keys, limits, amount), True


async def release(redis, keys: Sequence[str], *, amount: int = 1,
                  in_memory: bool = False) -> None:
    """Give a reservation back. Never raises."""
    import asyncio

    if in_memory or redis is None:
        apply_release(_MEMORY, keys, amount)
        return
    try:
        await asyncio.wait_for(redis.eval(RELEASE_LUA, len(keys), *keys, amount),
                               timeout=REDIS_TIMEOUT_S)
    except Exception as exc:  # noqa: BLE001
        logger.debug("quota release failed: %s", exc)


# --------------------------------------------------------------------------- #
# A turn's quota
# --------------------------------------------------------------------------- #

@dataclass
class TurnQuota:
    """The reservation of one turn (``services/shades_service.py``)."""

    guild_id: int
    user_id: int
    period: str
    period_id: str
    limits: Limits
    allowed: bool = True
    reserved: bool = False
    in_memory: bool = False
    full: Optional[str] = None           # "member" | "pool:<role>" | "cap"
    keys: Tuple[str, ...] = ()
    ttl: int = 0

    def record(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"allowed": self.allowed}
        if self.limits.exempt:
            out["exempt"] = True
        if self.full:
            out["full"] = self.full
        if self.in_memory:
            out["memory"] = True
        return out


def _role_ids(member) -> List[int]:
    return [int(getattr(r, "id", r)) for r in (getattr(member, "roles", None) or ())]


def limits_for(settings: Settings, member, guild, commanders=None) -> Limits:
    return combine(settings, _role_ids(member),
                   exempt=is_exempt(settings, member, guild, commanders))


async def reserve_turn(redis, settings: Settings, guild, member, user_id: int, *,
                       commanders=None, now: Optional[float] = None) -> TurnQuota:
    """Reserve one exchange for ``user_id`` (after the gate, before the full turn)."""
    pid = period_id(settings.period, settings.timezone, now)
    limits = limits_for(settings, member, guild, commanders)
    guild_id = int(getattr(guild, "id", 0) or 0)
    quota = TurnQuota(guild_id, user_id, settings.period, pid, limits)
    if limits.exempt:
        return quota
    if limits.individual == 0:
        # Cut (a 0 cap or limit): refused without touching Redis.
        quota.allowed, quota.full = False, "cap" if limits.capped else "member"
        return quota
    keys = [member_key(guild_id, user_id, pid)]
    lims = [-1 if limits.individual is None else limits.individual]
    for role_id, limit in limits.pools:
        keys.append(pool_key(guild_id, role_id, pid))
        lims.append(limit)
    keys.append(total_key(guild_id, pid))
    lims.append(-1)
    ttl = seconds_left(settings.period, settings.timezone, now) + TTL_MARGIN_S
    code, in_memory = await reserve(redis, keys, lims, ttl=ttl)
    quota.in_memory, quota.ttl = in_memory, ttl
    if code == 1:
        quota.reserved, quota.keys = True, tuple(keys)
        return quota
    quota.allowed = False
    index = -code - 1
    if index == 0:
        quota.full = "cap" if limits.capped else "member"
    else:
        quota.full = f"pool:{limits.pools[index - 1][0]}"
    return quota


async def settle(redis, quota: Optional[TurnQuota], outcome: Optional[str]) -> None:
    """End of the turn: a turn that did not answer gives its exchange back."""
    if quota is None or not quota.reserved or outcome in COUNTED:
        return
    quota.reserved = False
    await release(redis, quota.keys, in_memory=quota.in_memory)


# --------------------------------------------------------------------------- #
# Limit reached: exceptions, the one-time sentence
# --------------------------------------------------------------------------- #

_EXCEPTION_WORDS: Optional[Tuple[str, ...]] = None


def _exception_words() -> Tuple[str, ...]:
    global _EXCEPTION_WORDS
    if _EXCEPTION_WORDS is None:
        words: List[str] = []
        try:
            from actions import registry
            for name in EXCEPTION_ACTIONS:
                spec = registry.get(name)
                if spec is not None:
                    words.extend(w.casefold() for w in spec.keywords)
        except Exception:  # noqa: BLE001
            pass
        _EXCEPTION_WORDS = tuple(dict.fromkeys(words))
    return _EXCEPTION_WORDS


def is_exception(text: str, *, distress: bool = False) -> bool:
    """A request that passes a reached limit: distress (CR-06), a report to the
    staff or the team, a privacy request (§9.7). The words are the keywords of
    those actions (``EXCEPTION_ACTIONS``): erring on the side of answering."""
    if distress:
        return True
    folded = (text or "").casefold()
    return any(word in folded for word in _exception_words())


async def notice_due(redis, quota: TurnQuota) -> bool:
    """True once per member and period (the in-voice "that's enough for today")."""
    key = notice_key(quota.guild_id, quota.user_id, quota.period_id)
    ttl = quota.ttl or (seconds_left(quota.period) + TTL_MARGIN_S)
    if redis is None or quota.in_memory:
        if _MEMORY.get(key):
            return False
        _MEMORY[key] = 1
        return True
    try:
        return bool(await redis.set(key, "1", ex=int(ttl), nx=True))
    except Exception:  # noqa: BLE001 - doubt: stay silent rather than repeat
        return False


def voice_key(quota: TurnQuota) -> str:
    return "quota_hour" if quota.period == "hour" else "quota_day"


# --------------------------------------------------------------------------- #
# Usage (``/config`` screen, dashboard) and "how many left?"
# --------------------------------------------------------------------------- #

async def usage(redis, guild_id: int, settings: Settings, *,
                now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """This period's usage: ``{"total": n, "pools": {role_id: n}}``; None if unreadable."""
    import asyncio

    if redis is None:
        return None
    pid = period_id(settings.period, settings.timezone, now)
    roles = list(settings.role_pools)
    keys = [total_key(guild_id, pid)] + [pool_key(guild_id, r, pid) for r in roles]
    try:
        raw = await asyncio.wait_for(redis.mget(*keys), timeout=REDIS_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        return None
    values = [int(v or 0) for v in (raw or [])] + [0] * len(keys)
    return {"total": values[0], "pools": {r: values[i + 1] for i, r in enumerate(roles)}}


async def remaining(redis, settings: Settings, guild, member, user_id: int, *,
                    commanders=None, now: Optional[float] = None) -> Dict[str, Any]:
    """What a member has left this period (READ, nothing reserved)."""
    import asyncio

    limits = limits_for(settings, member, guild, commanders)
    out: Dict[str, Any] = {"period": settings.period,
                           "resets_in_minutes": -(-seconds_left(settings.period,
                                                                settings.timezone, now) // 60)}
    if limits.unlimited:
        out["unlimited"] = True
        if limits.exempt:
            out["exempt"] = True
        return out
    guild_id = int(getattr(guild, "id", 0) or 0)
    pid = period_id(settings.period, settings.timezone, now)
    keys = [member_key(guild_id, user_id, pid)] + [pool_key(guild_id, r, pid)
                                                   for r, _ in limits.pools]
    values: List[int] = []
    if redis is not None:
        try:
            values = [int(v or 0) for v in
                      await asyncio.wait_for(redis.mget(*keys), timeout=REDIS_TIMEOUT_S)]
        except Exception:  # noqa: BLE001
            values = []
    if not values:
        values = [int(_MEMORY.get(k, 0) or 0) for k in keys]
    if limits.individual is not None:
        used = values[0]
        out["member"] = {"used": used, "limit": limits.individual,
                         "left": max(0, limits.individual - used)}
    out["pools"] = [{"role_id": str(r), "used": values[i + 1], "limit": n,
                     "left": max(0, n - values[i + 1])}
                    for i, (r, n) in enumerate(limits.pools)]
    lefts = [p["left"] for p in out["pools"]] + (
        [out["member"]["left"]] if "member" in out else [])
    out["left"] = min(lefts) if lefts else None
    return out


def _stored_config(bot, guild_id: int):
    try:
        from modules.shades import cached_settings
        return cached_settings(bot, guild_id)
    except Exception:  # noqa: BLE001
        return None


def commanders_of(cfg) -> Optional[dict]:
    raw = getattr(cfg, "commanders", None)
    if raw is None:
        return None
    if hasattr(raw, "model_dump"):
        raw = raw.model_dump()
    return raw if isinstance(raw, dict) else None


async def left_action(ctx, params):
    """``quota.left`` (READ): the requester's own remaining exchanges."""
    from actions.spec import ActionResult

    member = getattr(ctx.actor, "member", None)
    if ctx.guild is None or member is None:
        return ActionResult.refused("quota_unavailable")
    cfg = _stored_config(ctx.bot, ctx.guild.id)
    settings = from_config(cfg)
    data = await remaining(getattr(ctx.bot, "redis", None), settings, ctx.guild, member,
                           int(getattr(member, "id", 0) or 0), commanders=commanders_of(cfg))
    return ActionResult(status="ok", done={"left": data.get("left")}, data=data)
