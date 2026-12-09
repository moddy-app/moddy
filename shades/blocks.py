"""Blocks and AI suspensions (PLAN §8.7 a / a bis).

One store: ``shade_blocks`` and ``shade_guild_suspensions`` (P1-02,
``db/repositories/shades.py``). The hot path never runs SQL: answers come
from Redis caches written next to every change, with a TTL aligned on
``expires_at`` (no TTL for a permanent block):

- ``shades:block:<guild_id>:<user_id>`` — blocks posed for that guild
  (``guild`` / ``auto`` / ``shade`` sources, or a team block on one guild);
- ``shades:block:global:<user_id>`` — team blocks valid on every shade;
- ``shades:suspended:<guild_id>`` — the guild is suspended from AI features;
- ``shades:blocks:loaded`` — marker: the caches above were filled from the
  database. When it is missing (fresh Redis, flush) the caches are rebuilt
  once in the background (``shades:blocks:loading`` lock) and the calls made
  meanwhile read the database.

**Redis unavailable / caches not loaded yet** → the perception path answers
"not blocked" and never runs SQL (without Redis the shade cannot take a turn
anyway: no turn lock). The gateway's AI-suspension check reads the database
instead, through a small bounded in-memory cache (:data:`MEMORY_SIZE`
entries, :data:`MEMORY_TTL_S` seconds). Without database either → not
suspended (the team's tools need the database to pose one in the first place).

A guild can never lift a team block (``lift_block(..., guild_id=…)``
excludes ``source='team'``). Suspending a guild also refuses every AI call
carrying a GUILD quota target of that guild, in the gateway
(``gateway.set_ai_suspension_check``, wired by ``cogs/shades.py``).
"""

from __future__ import annotations

import json
import logging
import time
from collections import OrderedDict
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger("moddy.shades.blocks")

LOADED_KEY = "shades:blocks:loaded"
LOADING_KEY = "shades:blocks:loading"
NOTICE_TTL_S = 7 * 86400
MEMORY_SIZE = 2048
MEMORY_TTL_S = 30.0


def block_key(guild_id: Optional[int], user_id: int) -> str:
    return f"shades:block:{'global' if guild_id is None else guild_id}:{user_id}"


def suspended_key(guild_id: int) -> str:
    return f"shades:suspended:{guild_id}"


def notice_key(guild_id: int, user_id: int) -> str:
    return f"shades:blocked_notice:{guild_id}:{user_id}"


def _redis(bot):
    return getattr(bot, "redis", None)


def _repo(bot):
    return getattr(getattr(bot, "db", None), "shades", None)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _ttl(expires_at: Optional[datetime], now: Optional[datetime] = None) -> Optional[int]:
    """Seconds until ``expires_at`` (None = permanent, 0 = already over)."""
    if expires_at is None:
        return None
    return max(0, int((expires_at - (now or _now())).total_seconds()))


# --------------------------------------------------------------------------- #
# Bounded memory cache (Redis down)
# --------------------------------------------------------------------------- #

class _Memory:
    def __init__(self, size: int = MEMORY_SIZE, ttl: float = MEMORY_TTL_S):
        self.size, self.ttl = size, ttl
        self._data: "OrderedDict[str, Tuple[float, bool]]" = OrderedDict()

    def get(self, key: str) -> Optional[bool]:
        hit = self._data.get(key)
        if hit is None or hit[0] < time.monotonic():
            self._data.pop(key, None)
            return None
        self._data.move_to_end(key)
        return hit[1]

    def put(self, key: str, value: bool) -> None:
        self._data[key] = (time.monotonic() + self.ttl, value)
        self._data.move_to_end(key)
        while len(self._data) > self.size:
            self._data.popitem(last=False)

    def clear(self) -> None:
        self._data.clear()


_memory = _Memory()


# --------------------------------------------------------------------------- #
# Cache writes
# --------------------------------------------------------------------------- #

def _cache_value(rows: List[Dict[str, Any]]) -> Tuple[str, Optional[int]]:
    """One cache entry for the blocks of a (guild, user) pair: JSON + TTL."""
    sources = sorted({r.get("source") for r in rows if r.get("source")})
    ttls = [_ttl(r.get("expires_at")) for r in rows]
    ttl = None if any(t is None for t in ttls) else max(ttls)
    return json.dumps({"sources": sources}), ttl


async def _write_cache(redis, key: str, rows: List[Dict[str, Any]]) -> None:
    if redis is None:
        return
    if not rows:
        await redis.delete(key)
        return
    value, ttl = _cache_value(rows)
    if ttl == 0:
        await redis.delete(key)
    elif ttl is None:
        await redis.set(key, value)
    else:
        await redis.set(key, value, ex=ttl)


async def _refresh_user(bot, user_id: int, guild_id: Optional[int]) -> None:
    """Rebuild the cache entries of ``user_id`` from the database."""
    repo, redis = _repo(bot), _redis(bot)
    _memory.clear()
    if repo is None or redis is None:
        return
    rows = await repo.active_blocks_for(user_id, guild_id)
    try:
        await _write_cache(redis, block_key(None, user_id),
                           [r for r in rows if r.get("guild_id") is None])
        if guild_id is not None:
            await _write_cache(redis, block_key(guild_id, user_id),
                               [r for r in rows if r.get("guild_id") == guild_id])
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades block cache write failed: %s", exc)


async def warm_cache(bot) -> bool:
    """Fill every cache from the database (once; ``LOADING_KEY`` lock)."""
    repo, redis = _repo(bot), _redis(bot)
    if repo is None or redis is None:
        return False
    try:
        if not await redis.set(LOADING_KEY, "1", ex=120, nx=True):
            return False
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for row in await repo.all_active_blocks():
            groups.setdefault(block_key(row.get("guild_id"), row["user_id"]), []).append(row)
        for key, rows in groups.items():
            await _write_cache(redis, key, rows)
        for row in await repo.all_active_guild_suspensions():
            await _write_suspension(redis, row["guild_id"], row.get("expires_at"))
        await redis.set(LOADED_KEY, str(int(time.time())))
        logger.info("Shades block caches loaded: %d entries", len(groups))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades block cache warm-up failed: %s", exc)
        return False
    finally:
        try:
            await redis.delete(LOADING_KEY)
        except Exception:  # noqa: BLE001
            pass


async def _write_suspension(redis, guild_id: int, expires_at: Optional[datetime]) -> None:
    if redis is None:
        return
    ttl = _ttl(expires_at)
    if ttl == 0:
        await redis.delete(suspended_key(guild_id))
    elif ttl is None:
        await redis.set(suspended_key(guild_id), "1")
    else:
        await redis.set(suspended_key(guild_id), "1", ex=ttl)


WARM_RETRY_S = 30.0


def _schedule_warm(bot) -> None:
    """At most one warm-up request per :data:`WARM_RETRY_S` per process."""
    spawn = getattr(bot, "spawn", None)
    if spawn is None:
        return
    now = time.monotonic()
    last = getattr(bot, "_shades_blocks_warm_at", None)
    if last is not None and now - last < WARM_RETRY_S:
        return
    try:
        bot._shades_blocks_warm_at = now
    except Exception:  # noqa: BLE001 - a frozen test double
        pass
    spawn(warm_cache(bot), name="shades-blocks-warm")


# --------------------------------------------------------------------------- #
# Hot path (perception + gateway)
# --------------------------------------------------------------------------- #

async def _cached(bot, keys: List[str]) -> Optional[bool]:
    """True / False from Redis, None when the database must answer."""
    redis = _redis(bot)
    if redis is None:
        return None
    try:
        values = await redis.mget(LOADED_KEY, *keys)
    except Exception as exc:  # noqa: BLE001
        logger.debug("Shades block cache read failed: %s", exc)
        return None
    if values[0] is None:
        _schedule_warm(bot)
        return None
    return any(v is not None for v in values[1:])


async def is_blocked(user_id: int, guild_id: Optional[int], *, bot: Any = None) -> bool:
    """True when ``user_id`` may not use the shade in ``guild_id``.

    Perception path: Redis only, **never SQL**. Caches not loaded yet (fresh
    Redis) → warm-up scheduled, False meanwhile (seconds). Redis failing →
    False: without Redis the shade cannot take a turn anyway.
    """
    if bot is None:
        return False
    keys = [block_key(None, user_id)] + ([block_key(guild_id, user_id)] if guild_id else [])
    return bool(await _cached(bot, keys))


async def is_guild_suspended(guild_id: Optional[int], *, bot: Any = None,
                             allow_db: bool = False) -> bool:
    """True when the guild is suspended from AI features by the Moddy team.

    ``allow_db=False`` (perception): like :func:`is_blocked`, Redis only.
    ``allow_db=True`` (the gateway, before an AI call): when Redis cannot
    answer, the database does, through a bounded in-memory cache
    (:data:`MEMORY_SIZE` entries, :data:`MEMORY_TTL_S` s).
    """
    if bot is None or not guild_id:
        return False
    hit = await _cached(bot, [suspended_key(int(guild_id))])
    if hit is not None:
        return hit
    if not allow_db:
        return False
    memo_key = f"s:{guild_id}"
    memo = _memory.get(memo_key)
    if memo is not None:
        return memo
    repo = _repo(bot)
    if repo is None:
        return False
    try:
        suspended = await repo.active_guild_suspension(int(guild_id)) is not None
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades suspension lookup failed: %s", exc)
        return False
    _memory.put(memo_key, suspended)
    return suspended


def gateway_check(bot):
    """The callable handed to ``gateway.set_ai_suspension_check``."""
    async def check(guild_id: str) -> bool:
        try:
            return await is_guild_suspended(int(guild_id), bot=bot, allow_db=True)
        except (TypeError, ValueError):
            return False
    return check


# --------------------------------------------------------------------------- #
# Writes (commands, staff, abuse)
# --------------------------------------------------------------------------- #

@dataclass(frozen=True)
class BlockResult:
    ok: bool
    block_id: Optional[int] = None
    expires_at: Optional[datetime] = None
    error: Optional[str] = None       # no_database | failed


class BlocksUnavailable(RuntimeError):
    pass


def _repo_or_raise(bot):
    repo = _repo(bot)
    if repo is None:
        raise BlocksUnavailable("database unavailable")
    return repo


def expiry(duration_s: Optional[int], now: Optional[datetime] = None) -> Optional[datetime]:
    return None if not duration_s else (now or _now()) + timedelta(seconds=int(duration_s))


async def block(bot, *, user_id: int, guild_id: Optional[int], source: str,
                level: Optional[str] = None, reason: Optional[str] = None,
                author_id: Optional[int] = None, duration_s: Optional[int] = None) -> BlockResult:
    """Pose a block (``guild_id`` None = every shade, team only)."""
    try:
        repo = _repo_or_raise(bot)
        expires_at = expiry(duration_s)
        block_id = await repo.add_block(user_id=user_id, source=source, guild_id=guild_id,
                                        level=level, reason=(reason or None) and reason[:500],
                                        author_id=author_id, expires_at=expires_at)
    except BlocksUnavailable:
        return BlockResult(False, error="no_database")
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades block failed: %s", exc)
        return BlockResult(False, error="failed")
    await _refresh_user(bot, user_id, guild_id)
    return BlockResult(True, block_id, expires_at)


@dataclass(frozen=True)
class UnblockResult:
    lifted: int = 0
    team_block_remains: bool = False
    error: Optional[str] = None


async def unblock(bot, *, user_id: int, guild_id: Optional[int], lifted_by: int,
                  as_team: bool = False) -> UnblockResult:
    """Lift the blocks of ``user_id``.

    - a server (``as_team=False``): its own guild's blocks, never a team one;
    - the team (``as_team=True``): with ``guild_id`` None, the global team
      blocks; with a ``guild_id``, every block on that guild too.
    """
    try:
        repo = _repo_or_raise(bot)
        rows = await repo.active_blocks_for(user_id, guild_id)
        lifted = 0
        for row in rows:
            if as_team:
                if guild_id is None and row.get("guild_id") is not None:
                    continue
                ok = await repo.lift_block(row["id"], lifted_by)
            else:
                if row.get("guild_id") != guild_id or row.get("source") == "team":
                    continue
                ok = await repo.lift_block(row["id"], lifted_by, guild_id=guild_id)
            lifted += int(bool(ok))
        remaining = await repo.active_blocks_for(user_id, guild_id)
    except BlocksUnavailable:
        return UnblockResult(error="no_database")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades unblock failed: %s", exc)
        return UnblockResult(error="failed")
    await _refresh_user(bot, user_id, guild_id)
    return UnblockResult(lifted, any(r.get("source") == "team" for r in remaining))


async def list_guild_blocks(bot, guild_id: int, limit: int = 25) -> List[Dict[str, Any]]:
    repo = _repo(bot)
    if repo is None:
        return []
    try:
        return await repo.active_blocks_in_guild(guild_id, limit=limit)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades block list failed: %s", exc)
        return []


async def suspend(bot, *, guild_id: int, author_id: Optional[int], reason: Optional[str] = None,
                  duration_s: Optional[int] = None) -> BlockResult:
    try:
        repo = _repo_or_raise(bot)
        expires_at = expiry(duration_s)
        sid = await repo.add_guild_suspension(guild_id=guild_id, author_id=author_id,
                                              reason=(reason or None) and reason[:500],
                                              expires_at=expires_at)
    except BlocksUnavailable:
        return BlockResult(False, error="no_database")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades suspension failed: %s", exc)
        return BlockResult(False, error="failed")
    _memory.clear()
    try:
        await _write_suspension(_redis(bot), guild_id, expires_at)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades suspension cache write failed: %s", exc)
    return BlockResult(True, sid, expires_at)


async def unsuspend(bot, *, guild_id: int, lifted_by: int) -> UnblockResult:
    try:
        repo = _repo_or_raise(bot)
        count = await repo.lift_guild_suspension(guild_id, lifted_by)
    except BlocksUnavailable:
        return UnblockResult(error="no_database")
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades unsuspension failed: %s", exc)
        return UnblockResult(error="failed")
    _memory.clear()
    redis = _redis(bot)
    if redis is not None:
        try:
            await redis.delete(suspended_key(guild_id))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Shades suspension cache delete failed: %s", exc)
    return UnblockResult(count)


async def notice_due(bot, guild_id: int, user_id: int) -> bool:
    """True the first time an auto-blocked member should hear about it."""
    redis = _redis(bot)
    if redis is None:
        return False
    try:
        return bool(await redis.set(notice_key(guild_id, user_id), "1", ex=NOTICE_TTL_S,
                                    nx=True))
    except Exception:  # noqa: BLE001
        return False
