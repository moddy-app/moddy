"""``server.search_messages``: Discord's *Search Guild Messages* for a shade
(PLAN §9.5, P2-07).

The pure rules are in :mod:`shades.search`; this file does the I/O:

- the raw HTTP call (discord.py has no method for this endpoint, so it goes
  through ``bot.http.request`` with a ``Route``, like
  ``modules/bot_customization.py``). It is a call to Discord, not to the
  gateway (PLAN §5.3);
- ``202`` (index not ready): remembered per guild for ``retry_after``
  (bounded 5-60 s); the shade says it cannot search yet, it does not wait;
- a short Redis cache per normalised query (:data:`CACHE_TTL_S`), holding
  the trimmed hits **before** filtering (the filter runs on every use, for
  whoever asks, where they ask);
- a daily quota per guild (:data:`DAILY_LIMIT` Discord calls, cache hits are
  free), Redis counter ``shades:search:quota:{guild}:{YYYYMMDD}``.

Fail-closed: no Redis (no quota, no cache) or no Shades config in memory
means no search. A search that returned results makes the rest of the turn
**read-only** (``ctx.read_only``): a trapped message among the results can
never lead to a write in the same turn (PLAN §8.4 b).
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, List, Optional

from actions.spec import ActionContext, ActionResult

logger = logging.getLogger("moddy.services.message_search")

#: Seconds a query's raw hits stay in Redis.
CACHE_TTL_S = 120
#: Discord calls per guild per UTC day.
DAILY_LIMIT = 50
#: Seconds the Discord call may take.
HTTP_TIMEOUT_S = 8.0
REDIS_TIMEOUT_S = 0.5
_QUOTA_KEY_TTL_S = 172800

_TEXT_KINDS = {"text", "news", "voice", "stage_voice", "forum", "media",
               "public_thread", "news_thread", "private_thread"}


async def _timed(coro, timeout: float = REDIS_TIMEOUT_S):
    return await asyncio.wait_for(coro, timeout)


# --------------------------------------------------------------------------- #
# Discord
# --------------------------------------------------------------------------- #

async def fetch(bot, guild_id: int, query) -> Any:
    """``GET /guilds/{guild_id}/messages/search``; the raw JSON body (200 or 202).

    Raises ``discord.HTTPException`` (``Forbidden``…) like any discord.py call.
    """
    import discord

    route = discord.http.Route("GET", "/guilds/{guild_id}/messages/search", guild_id=guild_id)
    return await asyncio.wait_for(bot.http.request(route, params=list(query)),
                                  HTTP_TIMEOUT_S)


# --------------------------------------------------------------------------- #
# The guild's live state → shades.search.Visibility
# --------------------------------------------------------------------------- #

def _type_name(channel) -> Optional[str]:
    return getattr(getattr(channel, "type", None), "name", None)


def _channel_of(guild, channel_id: int):
    getter = getattr(guild, "get_channel_or_thread", None) or getattr(guild, "get_channel", None)
    return getter(int(channel_id)) if callable(getter) else None


def visibility(ctx: ActionContext, settings):
    """What this requester may read here (``shades.search.Visibility``)."""
    from shades import confidentiality
    from shades.search import Visibility

    cache = confidentiality.audiences
    guild, channel, member = ctx.guild, ctx.channel, ctx.actor.member

    def audience_of(channel_id: int):
        found = _channel_of(guild, channel_id)
        return cache.get(found) if found is not None else None

    def requester_can_read(channel_id: int) -> bool:
        found = _channel_of(guild, channel_id)
        if not confidentiality.member_can_view(found, member):
            return False
        try:  # a member without history cannot search a channel either
            return bool(found.permissions_for(member).read_message_history)
        except Exception:  # noqa: BLE001 - doubt = no access
            return False

    dest = cache.get(channel) if channel is not None else None
    if dest is None or not dest.known:  # its own messages only, nothing from elsewhere
        dest = confidentiality.unknown(getattr(channel, "id", 0) or 0, getattr(guild, "id", 0))
    return Visibility(dest=dest, audience_of=audience_of, requester_can_read=requester_can_read,
                      is_confidential=settings.is_confidential, is_blind=settings.is_blind,
                      initiative=ctx.initiative)


def searchable_channels(guild, view) -> Optional[List[int]]:
    """The channels sent to Discord as ``channel_id`` (fewer matches lost to the
    filter). None when there are too many to list: the filter alone decides."""
    from shades.search import MAX_CHANNEL_FILTER

    candidates = list(getattr(guild, "channels", None) or ()) + list(
        getattr(guild, "threads", None) or ())
    allowed: List[int] = []
    for channel in candidates:
        if _type_name(channel) not in _TEXT_KINDS:
            continue
        if view.channel_allowed(int(channel.id)):
            allowed.append(int(channel.id))
            if len(allowed) > MAX_CHANNEL_FILTER:
                return None
    return allowed


# --------------------------------------------------------------------------- #
# Redis: cache, pending index, quota
# --------------------------------------------------------------------------- #

async def _cached(redis, key: str):
    from shades.search import Hit

    raw = await _timed(redis.get(key))
    if raw is None:
        return None
    if isinstance(raw, bytes):
        raw = raw.decode()
    return [Hit.from_dict(d) for d in json.loads(raw)]


async def _store(redis, key: str, hits) -> None:
    try:
        body = json.dumps([h.to_dict() for h in hits], ensure_ascii=False,
                          separators=(",", ":"))
        await _timed(redis.set(key, body, ex=CACHE_TTL_S))
    except Exception as exc:  # noqa: BLE001 - a missed cache costs one call
        logger.debug("search cache write failed: %s", exc)


async def _quota_left(redis, guild_id: int) -> bool:
    from shades.search import quota_key

    raw = await _timed(redis.get(quota_key(guild_id)))
    return int(raw or 0) < DAILY_LIMIT


async def _consume(redis, guild_id: int) -> None:
    from shades.search import quota_key

    key = quota_key(guild_id)
    try:
        await _timed(redis.incr(key))
        await _timed(redis.expire(key, _QUOTA_KEY_TTL_S))
    except Exception as exc:  # noqa: BLE001
        logger.warning("search quota not counted for %s: %s", guild_id, exc)


# --------------------------------------------------------------------------- #
# The handler
# --------------------------------------------------------------------------- #

def _settings(ctx: ActionContext):
    try:
        from modules.shades import cached_settings
        return cached_settings(ctx.bot, getattr(ctx.guild, "id", None))
    except Exception:  # noqa: BLE001
        return None


def _name(guild, user_id: int) -> Optional[str]:
    get_member = getattr(guild, "get_member", None)
    member = get_member(user_id) if callable(get_member) else None
    return getattr(member, "display_name", None) if member is not None else None


async def _hits(ctx: ActionContext, redis, query) -> ActionResult | list:
    """The raw hits of ``query``: cache, pending index, quota, then Discord."""
    import discord

    from shades import search

    guild_id = int(ctx.guild.id)
    key = search.cache_key(guild_id, query)
    try:
        cached = await _cached(redis, key)
        if cached is not None:
            return cached
        if await _timed(redis.get(search.pending_key(guild_id))):
            return ActionResult.failed("search_index_pending")
        if not await _quota_left(redis, guild_id):
            return ActionResult.refused("search_quota")
    except Exception as exc:  # noqa: BLE001 - no Redis: no quota, no search
        logger.info("message search unavailable (Redis): %s", exc)
        return ActionResult.failed("search_unavailable")

    try:
        body = await fetch(ctx.bot, guild_id, query)
    except discord.Forbidden:
        return ActionResult.failed("search_forbidden")
    except (discord.HTTPException, asyncio.TimeoutError, OSError) as exc:
        logger.info("message search failed in %s: %s", guild_id, exc)
        return ActionResult.failed("search_failed")
    await _consume(redis, guild_id)
    answer = search.parse_response(body)
    if isinstance(answer, search.Pending):
        try:
            await _timed(redis.set(search.pending_key(guild_id), "1",
                                   ex=search.retry_seconds(answer)))
        except Exception:  # noqa: BLE001
            pass
        return ActionResult.failed("search_index_pending")
    await _store(redis, key, answer.hits)
    return list(answer.hits)


async def search(ctx: ActionContext, params) -> ActionResult:
    from shades import privacy, search as core

    guild, channel = ctx.guild, ctx.channel
    if guild is None or channel is None:
        return ActionResult.refused("surface")
    if params.empty:
        return ActionResult.refused("search_empty")
    if not core.day_range(params.after, params.before):
        return ActionResult.refused("search_period")
    if not ctx.initiative and ctx.actor.member is None:
        return ActionResult.refused("surface")
    from shades.native_actions import turn_state
    state = turn_state(ctx)
    if state is not None and state.restricted:   # P2-16: a guardrail is down
        return ActionResult.refused("search_restricted")
    redis = getattr(ctx.bot, "redis", None)
    settings = _settings(ctx)
    if redis is None or settings is None:  # fail closed
        return ActionResult.failed("search_unavailable")

    view = visibility(ctx, settings)
    if params.channel_id is not None:
        if _channel_of(guild, int(params.channel_id)) is None \
                or not view.channel_allowed(int(params.channel_id)):
            # Same answer for "does not exist" and "not for you here".
            return ActionResult.refused("search_channel")
        channels: List[int] = []
    else:
        listed = searchable_channels(guild, view)
        if listed is not None and not listed:
            return ActionResult("ok", data=core.payload([]))
        channels = listed or []

    found = await _hits(ctx, redis, core.discord_query(params, channel_ids=channels))
    if isinstance(found, ActionResult):
        return found

    opted: Dict[int, bool] = {}
    for author_id in {h.author_id for h in found}:
        try:
            opted[author_id] = await privacy.is_opted_out(author_id, guild.id, bot=ctx.bot)
        except Exception:  # noqa: BLE001 - doubt = not read
            opted[author_id] = True
    filtered = core.filter_hits(found, view, opted_out=lambda uid: opted.get(uid, True))
    results = [core.summarize(hit, query=params.query, author_name=_name(guild, hit.author_id))
               for hit in filtered.kept[:params.limit]]
    results = await _guard_excerpts(ctx, results)
    if results:
        # Untrusted member text is now in this turn: nothing may write after it.
        ctx.read_only = True
    return ActionResult("ok", data=core.payload(results),
                        done={"results": len(results), "filtered": filtered.reasons})


async def _guard_excerpts(ctx: ActionContext, results: list) -> list:
    """External guardrails on the kept excerpts (P2-16, PLAN §8.9 point 2): a
    flagged one (active mode) or any when a configured detector failed is
    replaced by ``WITHHELD_EXCERPT``, never passed on."""
    if not results:
        return results
    from shades import guardrails
    from shades.search import WITHHELD_EXCERPT

    texts = [str(r.get("excerpt") or "") if isinstance(r, dict) else "" for r in results]
    texts = ["" if t == WITHHELD_EXCERPT else t for t in texts]   # already withheld
    keep = await guardrails.screen(ctx.bot, texts, guild_id=ctx.guild.id,
                                   user_id=ctx.actor.id, correlation_id=ctx.turn_id)
    out = []
    for result, ok in zip(results, keep):
        if not ok and isinstance(result, dict):
            result = {**result, "excerpt": WITHHELD_EXCERPT}
        out.append(result)
    return out
