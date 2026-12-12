"""Members' privacy rights: not being read, erasure (PLAN §9.7).

**Not being read** (:func:`opt_out`): the shade ignores the member everywhere
(``"global"``) or on one server. Their messages are not perceived, not stored
in the ring, not summarised, not searched, not memorised, and their entries
still in the rings and conversations are removed at once. Only the member can
come back, from ``/preferences`` (:func:`opt_in`).

- Source of truth: ``shade_privacy`` (``scope_guild_id`` 0 = everywhere).
- Hot path (:func:`is_opted_out`, called by the perception for **every**
  message): Redis SETs ``shades:optout:global`` / ``shades:optout:<guild_id>``,
  rebuilt from the database when Redis was flushed (``shades:optout:loaded``
  marker). Redis up but not rebuilt yet → a bounded in-memory cache filled on
  demand from the database (one query per member per minute at most); a
  database error there → **opted out** (doubt protects the member); no
  database at all → nobody can have opted out. Redis down → the memory cache
  only, no query: without Redis nothing is stored and no turn can run.

**Erasure** (:func:`erase_my_data`): deletes everything **Shades** knows of
the member — turns where they are the requester or whose prompt held their
words (whole turns are deleted, never rewritten: a rewritten compressed
prompt could keep a trace of them, a few days of debugging data is not worth
that risk), their ring entries, their conversation entries (a conversation
they were alone in is deleted with the shade's replies), their attempt
counters and their non-severe attempts. Kept on legitimate security grounds
(to be validated legally): active blocks and ``severe`` attempts for their
retention time. Later sessions add what they store through
:func:`register_eraser` (memory notes P2-06, archives P2-20).

Only the member themself can do either: callers pass the clicking user's id,
never someone else's.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Iterable, List, Optional, Set, Union

from automod.cache import MISS, LruTtlCache

logger = logging.getLogger("moddy.shades.privacy")

GLOBAL = "global"
GLOBAL_SCOPE_ID = 0

LOADED_KEY = "shades:optout:loaded"
LOADING_KEY = "shades:optout:loading"
REDIS_TIMEOUT = 1.0
MEMORY_SIZE = 4096
MEMORY_TTL_S = 60.0
WARM_RETRY_S = 30.0
#: Erasure deletes turns in bounded batches; this caps one request.
ERASE_MAX_BATCHES = 50
ERASE_BATCH = 1000

Scope = Union[int, str]

_memory: LruTtlCache = LruTtlCache(MEMORY_SIZE, MEMORY_TTL_S)


def optout_key(scope: Scope) -> str:
    scope_id = scope_id_of(scope)
    return "shades:optout:global" if scope_id == GLOBAL_SCOPE_ID else f"shades:optout:{scope_id}"


def scope_id_of(scope: Scope) -> int:
    if scope == GLOBAL or scope == GLOBAL_SCOPE_ID:
        return GLOBAL_SCOPE_ID
    value = int(scope)
    if value <= 0:
        raise ValueError(f"invalid privacy scope {scope!r}")
    return value


def _redis(bot):
    return getattr(bot, "redis", None)


def _repo(bot):
    return getattr(getattr(bot, "db", None), "shades", None)


async def _timed(coro):
    return await asyncio.wait_for(coro, timeout=REDIS_TIMEOUT)


# --------------------------------------------------------------------------- #
# Hot path
# --------------------------------------------------------------------------- #

def _schedule_warm(bot) -> None:
    spawn = getattr(bot, "spawn", None)
    if spawn is None:
        return
    now = time.monotonic()
    last = getattr(bot, "_shades_optout_warm_at", None)
    if last is not None and now - last < WARM_RETRY_S:
        return
    try:
        bot._shades_optout_warm_at = now
    except Exception:  # noqa: BLE001 - a frozen test double
        pass
    spawn(warm_cache(bot), name="shades-optout-warm")


_DOWN = object()


async def _from_redis(bot, user_id: int, guild_id: Optional[int]):
    """True / False from Redis; None when cold (database answers); ``_DOWN``
    when Redis failed."""
    redis = _redis(bot)
    if redis is None:
        return _DOWN
    try:
        pipe = redis.pipeline(transaction=False)
        pipe.get(LOADED_KEY)
        pipe.sismember(optout_key(GLOBAL), str(user_id))
        if guild_id:
            pipe.sismember(optout_key(guild_id), str(user_id))
        values = await _timed(pipe.execute())
    except Exception as exc:  # noqa: BLE001
        logger.debug("Shades opt-out cache read failed: %s", exc)
        return _DOWN
    if values[0] is None:
        _schedule_warm(bot)
        return None
    return any(bool(v) for v in values[1:])


async def _from_database(bot, user_id: int, guild_id: Optional[int]) -> bool:
    cached = _memory.get(user_id)
    if cached is MISS:
        repo = _repo(bot)
        if repo is None:
            return False  # no database: nobody can have opted out
        try:
            cached = frozenset(await repo.opted_out_scopes(user_id))
        except Exception as exc:  # noqa: BLE001 - doubt protects the member
            logger.warning("Shades opt-out lookup failed for %s: %s", user_id, exc)
            return True
        _memory.set(user_id, cached)
    return GLOBAL_SCOPE_ID in cached or (guild_id is not None and guild_id in cached)


async def is_opted_out(user_id: int, guild_id: Optional[int], *, bot: Any = None) -> bool:
    """True when ``user_id`` asked not to be read here (or everywhere)."""
    if bot is None:
        return False
    answer = await _from_redis(bot, user_id, guild_id)
    if answer is _DOWN:
        # No Redis: nothing is stored (no ring) and no turn can run (no lock),
        # so the database is not queried per message; a member already looked
        # up stays answered from memory.
        cached = _memory.get(user_id)
        if cached is MISS:
            return False
        return GLOBAL_SCOPE_ID in cached or (guild_id is not None and guild_id in cached)
    if answer is not None:
        return answer
    return await _from_database(bot, user_id, guild_id)


async def warm_cache(bot) -> bool:
    """Rebuild the Redis SETs from ``shade_privacy`` (once; lock)."""
    repo, redis = _repo(bot), _redis(bot)
    if repo is None or redis is None:
        return False
    try:
        if not await _timed(redis.set(LOADING_KEY, "1", ex=120, nx=True)):
            return False
        groups: Dict[int, List[str]] = {}
        for row in await repo.all_opt_outs():
            groups.setdefault(int(row["scope_guild_id"]), []).append(str(row["user_id"]))
        for scope_id, users in groups.items():
            for start in range(0, len(users), 1000):
                await _timed(redis.sadd(optout_key(scope_id), *users[start:start + 1000]))
        await _timed(redis.set(LOADED_KEY, str(int(time.time()))))
        logger.info("Shades opt-out caches loaded: %d scopes", len(groups))
        return True
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades opt-out warm-up failed: %s", exc)
        return False
    finally:
        try:
            await _timed(redis.delete(LOADING_KEY))
        except Exception:  # noqa: BLE001
            pass


# --------------------------------------------------------------------------- #
# Not being read
# --------------------------------------------------------------------------- #

@dataclass
class PrivacyResult:
    ok: bool
    error: Optional[str] = None
    ring_removed: int = 0
    conversations: int = 0


def _shade_guild_ids(bot, scope_id: int) -> List[int]:
    if scope_id != GLOBAL_SCOPE_ID:
        return [scope_id]
    from shades import is_available

    return [int(g.id) for g in (getattr(bot, "guilds", None) or ()) if is_available(g.id)]


async def _purge_live_state(bot, user_id: int, guild_ids: Iterable[int]) -> tuple:
    """Ring entries and conversation entries of ``user_id`` in those guilds."""
    from shades import conversations, perception

    redis = _redis(bot)
    removed = touched = 0
    if redis is None:
        return 0, 0
    for guild_id in guild_ids:
        for channel_id in await perception.ring_channels(redis, guild_id):
            removed += await perception.remove_author(redis, channel_id, user_id)
            try:
                touched += await conversations.forget_user_in_channel(redis, channel_id, user_id)
            except Exception as exc:  # noqa: BLE001 - one channel never stops the rest
                logger.warning("Shades: forgetting %s in %s failed: %s", user_id, channel_id, exc)
    return removed, touched


async def opt_out(bot, user_id: int, scope: Scope) -> PrivacyResult:
    """The member stops being read (``"global"`` or a guild id). Idempotent."""
    scope_id = scope_id_of(scope)
    repo = _repo(bot)
    if repo is None:
        return PrivacyResult(False, "no_database")
    try:
        await repo.set_opt_out(user_id, scope_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades opt-out write failed for %s: %s", user_id, exc)
        return PrivacyResult(False, "db_error")
    _memory.discard(user_id)
    redis = _redis(bot)
    if redis is not None:
        try:
            await _timed(redis.sadd(optout_key(scope_id), str(user_id)))
        except Exception as exc:  # noqa: BLE001 - the memory/DB path still answers
            logger.warning("Shades opt-out cache write failed: %s", exc)
    removed, touched = await _purge_live_state(bot, user_id, _shade_guild_ids(bot, scope_id))
    return PrivacyResult(True, ring_removed=removed, conversations=touched)


async def opt_in(bot, user_id: int, scope: Scope) -> PrivacyResult:
    """The member is read again. Only reachable from ``/preferences``."""
    scope_id = scope_id_of(scope)
    repo = _repo(bot)
    if repo is None:
        return PrivacyResult(False, "no_database")
    try:
        await repo.clear_opt_out(user_id, scope_id)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades opt-in write failed for %s: %s", user_id, exc)
        return PrivacyResult(False, "db_error")
    _memory.discard(user_id)
    redis = _redis(bot)
    if redis is not None:
        try:
            await _timed(redis.srem(optout_key(scope_id), str(user_id)))
        except Exception as exc:  # noqa: BLE001
            logger.warning("Shades opt-in cache write failed: %s", exc)
    return PrivacyResult(True)


async def scopes(bot, user_id: int) -> Optional[Set[int]]:
    """The member's opt-out scopes (0 = everywhere); None when unknown."""
    repo = _repo(bot)
    if repo is None:
        return set()
    try:
        return set(await repo.opted_out_scopes(user_id))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades opt-out read failed for %s: %s", user_id, exc)
        return None


# --------------------------------------------------------------------------- #
# Erasure
# --------------------------------------------------------------------------- #

Eraser = Callable[[Any, int], Awaitable[Dict[str, int]]]
#: name -> eraser. P2-06 (memory notes) and P2-20 (archives) register theirs.
ERASERS: Dict[str, Eraser] = {}


def register_eraser(name: str, fn: Eraser) -> None:
    ERASERS[name] = fn


@dataclass
class EraseResult:
    ok: bool
    error: Optional[str] = None
    turns: int = 0
    attempts: int = 0
    ring_removed: int = 0
    conversations: int = 0
    counters: int = 0
    extra: Dict[str, Dict[str, int]] = field(default_factory=dict)
    #: kept on security grounds (PLAN §9.7)
    kept_blocks: int = 0
    complete: bool = True


async def _erase_counters(bot, user_id: int, guild_ids: Iterable[int]) -> int:
    """Short-lived attempt counters (the automatic block count stays: security)."""
    from shades import abuse

    redis = _redis(bot)
    if redis is None:
        return 0
    keys = []
    for guild_id in guild_ids:
        keys += [abuse.injections_key(guild_id, user_id), abuse.last_key(guild_id, user_id),
                 abuse.weary_key(guild_id, user_id)]
    if not keys:
        return 0
    try:
        return int(await _timed(redis.delete(*keys)) or 0)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades counter erasure failed: %s", exc)
        return 0


async def erase_my_data(bot, user_id: int) -> EraseResult:
    """Everything Shades knows of ``user_id``, minus security records."""
    repo = _repo(bot)
    if repo is None:
        return EraseResult(False, "no_database")
    result = EraseResult(True)
    try:
        for _ in range(ERASE_MAX_BATCHES):
            deleted = await repo.delete_user_turns(user_id, limit=ERASE_BATCH)
            result.turns += deleted
            if deleted < ERASE_BATCH:
                break
        else:
            result.complete = False  # the retention loop and a new request finish it
        for _ in range(ERASE_MAX_BATCHES):
            deleted = await repo.delete_user_attempts(user_id, keep_levels=("severe",),
                                                      limit=ERASE_BATCH)
            result.attempts += deleted
            if deleted < ERASE_BATCH:
                break
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades erasure failed for %s: %s", user_id, exc)
        return EraseResult(False, "db_error", turns=result.turns, attempts=result.attempts)

    guild_ids = _shade_guild_ids(bot, GLOBAL_SCOPE_ID)
    result.ring_removed, result.conversations = await _purge_live_state(bot, user_id, guild_ids)
    result.counters = await _erase_counters(bot, user_id, guild_ids)
    for name, eraser in list(ERASERS.items()):
        try:
            result.extra[name] = dict(await eraser(bot, user_id) or {})
        except Exception as exc:  # noqa: BLE001 - one extension never stops the others
            logger.warning("Shades eraser %s failed for %s: %s", name, user_id, exc)
            result.complete = False
    try:
        rows = await repo.active_blocks_for(user_id, None)
        result.kept_blocks = len(rows or ())
    except Exception:  # noqa: BLE001
        pass
    logger.info("Shades erasure for %s: %d turns, %d attempts, %d ring entries",
                user_id, result.turns, result.attempts, result.ring_removed)
    return result


async def _memory_eraser(bot, user_id: int) -> Dict[str, int]:
    """Memory notes (P2-06): every note about the member, their scope, their
    name on the server notes they wrote (``shades/memory/store.py``)."""
    from shades.memory import store

    return await store.erase_user(bot, user_id)


register_eraser("memory", _memory_eraser)


async def _archive_eraser(bot, user_id: int) -> Dict[str, int]:
    """Discord archives (P2-20): rewrite or delete every archive message the
    index lists for the member (``shades/archive.py``, imported on use)."""
    from shades import archive

    return await archive.erase_user(bot, user_id)


register_eraser("archives", _archive_eraser)
