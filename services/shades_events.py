"""Discord event subscriptions, wired (PLAN §4.2 ter, P2-13): index, tap, fire, actions.

Imported on first use only: by ``serverlogs/service.py`` when a server *has*
subscriptions to the event, by the ``events.*`` action handlers, and by the
cog at start (:func:`load_index`). Rules: ``shades/events.py``; storage:
``bot.db.event_subscriptions``.

**No SQL per event.** ``bot.shades_event_index`` = ``{guild_id: frozenset(bare
events)}`` is what the log service looks at; ``bot.shades_event_subs`` =
``{guild_id: (active rows,)}`` is what the tap matches against. Both are built
once at start (one query) and refreshed per server after every change (action,
panel, automatic pause). A server without subscriptions is not in them.

On an occurrence (:func:`tap`, synchronous): a plain snapshot, then a
background task (:func:`handle`) per matching subscription — dedupe, the
subject's opt-out, ``aggregate`` (Redis list + one delayed fire), cooldown and
chance drawn in code, an hourly cap per server and event, rights and
confidentiality re-checked, the shade's own subscription = an initiative
(quiet hours, budget), then a turn with no requester (P2-10's path). Never
raises: one subscription costs that subscription only (rule 13).
"""

from __future__ import annotations

import asyncio
import logging
import random
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from actions.spec import ActionContext, ActionResult
from shades import events as ev

logger = logging.getLogger("moddy.services.shades_events")

INDEX_ATTR = "shades_event_index"
SUBS_ATTR = "shades_event_subs"
REDIS_TIMEOUT_S = 1.0
MODERATION_TIMEOUT_S = 8.0
_sleep = asyncio.sleep


def _repo(bot):
    db = getattr(bot, "db", None)
    try:
        return getattr(db, "event_subscriptions", None)
    except Exception:  # noqa: BLE001
        return None


def _refused(code: str) -> ActionResult:
    return ActionResult.refused(f"event_{code}")


async def _r(coro):
    return await asyncio.wait_for(coro, timeout=REDIS_TIMEOUT_S)


def _spawn(bot, coro, name: str) -> None:
    spawn = getattr(bot, "spawn", None)
    if spawn is not None:
        spawn(coro, name=name)
    else:
        from utils import background
        background.spawn(coro, name=name)


# --------------------------------------------------------------------------- #
# The in-memory index (bounded: ≤ max_subscriptions per server, Shades servers only)
# --------------------------------------------------------------------------- #

def _set_guild(bot, guild_id: int, rows: List[Dict[str, Any]]) -> None:
    bare, active = ev.index_of(rows)
    index = dict(getattr(bot, INDEX_ATTR, None) or {})
    subs = dict(getattr(bot, SUBS_ATTR, None) or {})
    if active:
        index[guild_id], subs[guild_id] = bare, active
    else:
        index.pop(guild_id, None)
        subs.pop(guild_id, None)
    # Swapped whole: a reader never sees a half-built dict.
    setattr(bot, SUBS_ATTR, subs)
    setattr(bot, INDEX_ATTR, index)


async def load_index(bot) -> Optional[int]:
    """Build the index once (one query). Only the Shades test servers. Never raises;
    None when the database could not be read (the caller retries)."""
    import config

    repo = _repo(bot)
    if repo is None or not getattr(config, "SHADES_ENABLED", False):
        return 0
    guild_ids = [int(g) for g in (getattr(config, "SHADES_GUILD_IDS", ()) or ())]
    try:
        rows = await repo.list_active(guild_ids)
    except Exception:  # noqa: BLE001 - Postgres down: no subscription fires (rule 13)
        logger.warning("Shades event index could not load (database)")
        return None
    grouped: Dict[int, List[Dict[str, Any]]] = {}
    for row in rows:
        grouped.setdefault(int(row["guild_id"]), []).append(row)
    index, subs = {}, {}
    for gid, group in grouped.items():
        bare, active = ev.index_of(group)
        if active:
            index[gid], subs[gid] = bare, active
    setattr(bot, SUBS_ATTR, subs)
    setattr(bot, INDEX_ATTR, index)
    return sum(len(v) for v in subs.values())


async def refresh_guild(bot, guild_id: int) -> None:
    repo = _repo(bot)
    if repo is None:
        return
    try:
        rows = await repo.list_guild(guild_id, statuses=("active",))
    except Exception:  # noqa: BLE001 - keep the previous index
        logger.debug("event index refresh failed for %s", guild_id)
        return
    _set_guild(bot, guild_id, rows)


# --------------------------------------------------------------------------- #
# The tap (called by serverlogs/service.py only for an indexed event)
# --------------------------------------------------------------------------- #

def tap(bot, guild, event: str, *, channel=None, subject=None, actor=None, about=None) -> None:
    """Synchronous: plain snapshot now (no Discord object kept), the rest in background."""
    spec = ev.BY_BARE.get(event)
    if spec is None or guild is None:
        return
    rows = (getattr(bot, SUBS_ATTR, None) or {}).get(guild.id, ())
    snap = ev.snapshot(event, guild, channel=channel, subject=subject, actor=actor, about=about)
    matching = [r for r in rows if r.get("event") == spec.key
                and ev.matches(spec, r.get("filters") or {}, snap)]
    if not matching:
        return
    _spawn(bot, handle(bot, guild.id, snap, matching), f"shades-event-{guild.id}")


async def handle(bot, guild_id: int, snap: Dict[str, Any], rows: List[Dict[str, Any]], *,
                 rng: Callable[[], float] = random.random) -> List[Dict[str, Any]]:
    out = []
    for row in rows:
        try:
            out.append(await occurrence(bot, guild_id, row, snap, rng=rng))
        except Exception:  # noqa: BLE001 - one subscription costs that subscription only
            logger.exception("Shades event subscription %s failed", row.get("id"))
            out.append({"id": row.get("id"), "outcome": "crashed"})
    return out


async def occurrence(bot, guild_id: int, row: Dict[str, Any], snap: Dict[str, Any], *,
                     rng: Callable[[], float] = random.random) -> Dict[str, Any]:
    """One occurrence for one subscription: grouped, dropped, or fired."""
    from modules.shades import cached_settings
    from shades import privacy

    decision = {"id": row["id"], "guild_id": guild_id, "event": row["event"]}
    cfg = cached_settings(bot, guild_id)            # cached config: no SQL
    if cfg is None or not ev.settings_of(cfg).enabled:
        await _pause(bot, row, "shade_off")
        decision["outcome"] = "paused_shade_off"
        return decision
    for uid in ev.people(snap):
        if await privacy.is_opted_out(uid, guild_id, bot=bot):
            decision["outcome"] = "opted_out"     # events about them are ignored (§9.7)
            return decision
    spec = ev.spec_for(row.get("event"))
    if spec is not None and spec.in_channel:
        # A channel event is told only where every reader can already read that
        # channel (§8.8): checked per occurrence, before any grouping.
        from shades import is_available
        guild = bot.get_guild(guild_id) if is_available(guild_id) else None
        dest = _channel(guild, row["channel_id"])
        if guild is None or dest is None or confidential(bot, guild, spec, dest, snap):
            decision["outcome"] = "source_hidden"
            return decision
    redis = getattr(bot, "redis", None)
    if redis is None:
        decision["outcome"] = "no_redis"
        return decision
    line = ev.summary(snap)
    try:
        if not await _r(redis.set(f"shades:evt:seen:{row['id']}:{ev.dedupe_id(snap)}", "1",
                                  ex=ev.DEDUPE_S, nx=True)):
            decision["outcome"] = "duplicate"
            return decision
        if row.get("aggregate"):
            key = f"shades:evt:agg:{row['id']}"
            await _r(redis.rpush(key, line))
            await _r(redis.expire(key, ev.AGGREGATE_WINDOW_S * 3))
            count = await _r(redis.incr(f"{key}:n"))
            await _r(redis.expire(f"{key}:n", ev.AGGREGATE_WINDOW_S * 3))
            if count == 1:
                _spawn(bot, _flush_later(bot, guild_id, row, rng), f"shades-event-agg-{row['id']}")
            decision["outcome"] = "grouped"
            return decision
    except Exception:  # noqa: BLE001
        decision["outcome"] = "redis"
        return decision
    return await fire(bot, guild_id, row, [line], 1, decision, rng=rng)


async def _flush_later(bot, guild_id: int, row: Dict[str, Any], rng) -> Dict[str, Any]:
    await _sleep(ev.AGGREGATE_WINDOW_S)
    redis = getattr(bot, "redis", None)
    decision = {"id": row["id"], "guild_id": guild_id, "event": row["event"]}
    key = f"shades:evt:agg:{row['id']}"
    try:
        lines = [x.decode() if isinstance(x, bytes) else str(x)
                 for x in await _r(redis.lrange(key, 0, ev.AGGREGATE_SHOWN - 1))]
        count = int(await _r(redis.get(f"{key}:n")) or 0)
        await _r(redis.delete(key, f"{key}:n"))
    except Exception:  # noqa: BLE001
        decision["outcome"] = "redis"
        return decision
    if not lines:
        decision["outcome"] = "empty"
        return decision
    try:
        return await fire(bot, guild_id, row, lines, min(max(count, len(lines)), ev.AGGREGATE_MAX),
                          decision, rng=rng)
    except Exception:  # noqa: BLE001
        logger.exception("Shades grouped event %s failed", row.get("id"))
        decision["outcome"] = "crashed"
        return decision


# --------------------------------------------------------------------------- #
# Fire
# --------------------------------------------------------------------------- #

def _manages(member, guild=None, cfg=None) -> bool:
    """The rights to configure the shade (``commanders``, PLAN §12)."""
    if member is None:
        return False
    if guild is not None and getattr(member, "id", None) == getattr(guild, "owner_id", None):
        return True
    perms = getattr(member, "guild_permissions", None)
    if not (getattr(perms, "manage_guild", False) or getattr(perms, "administrator", False)):
        return False
    commanders = getattr(cfg, "commanders", None)
    roles = {int(r) for r in (getattr(commanders, "roles", None) or [])}
    if getattr(commanders, "mode", None) == "roles" and roles:
        return bool({getattr(r, "id", r) for r in (getattr(member, "roles", None) or ())} & roles)
    return True


async def _member(guild, user_id: Optional[int]):
    if not user_id:
        return None
    member = guild.get_member(user_id) if hasattr(guild, "get_member") else None
    if member is None and hasattr(guild, "fetch_member"):
        try:
            member = await guild.fetch_member(user_id)
        except Exception:  # noqa: BLE001 - left, or Discord down: treated as gone
            member = None
    return member


def _channel(guild, channel_id):
    getter = (getattr(guild, "get_channel_or_thread", None) or getattr(guild, "get_channel", None)
              if guild is not None else None)
    return getter(int(channel_id)) if callable(getter) and channel_id else None


def confidential(bot, guild, spec: ev.EventSpec, dest, snap: Dict[str, Any]) -> Optional[str]:
    """§8.8: a staff event only in the staff channel; a channel event only where every
    reader of the destination can read its channel. None = allowed."""
    from shades import staff_channel

    if spec.visibility == ev.STAFF:
        settings = staff_channel.settings_of(bot, guild.id)
        staff_id = getattr(settings, "staff_channel_id", None)
        if not staff_id or dest is None or int(staff_id) != int(dest.id):
            return "staff_only"
        return None
    source_id = (snap.get("channel") or {}).get("id")
    if spec.in_channel and source_id and int(source_id) != int(dest.id):
        source = _channel(guild, source_id)
        if source is None or not staff_channel.may_carry(dest, source):
            return "source_hidden"
    return None


async def refusal_at_fire(bot, row, guild, channel, cfg) -> Optional[tuple]:
    """``(reason, tell_staff)`` when the subscription must be paused, else None."""
    from shades import blocks, privacy
    from utils.bot_permissions import channel_missing

    if cfg is None or guild is None or not ev.settings_of(cfg).enabled:
        return "shade_off", False
    if await blocks.is_guild_suspended(row["guild_id"], bot=bot):
        return "suspended", False
    if channel is None or not cfg.perceives(channel.id, getattr(channel, "parent_id", None)) \
            or channel_missing(channel, getattr(guild, "me", None), ["send_messages"]):
        return "channel", True
    if not row.get("created_by"):
        return None if ev.settings_of(cfg).on_own else ("own_off", False)
    member = await _member(guild, row.get("requested_by") or row.get("created_by"))
    if member is None:
        return "requester_gone", True
    if await blocks.is_blocked(member.id, row["guild_id"], bot=bot) \
            or await privacy.is_opted_out(member.id, row["guild_id"], bot=bot):
        return "requester_blocked", True
    if not _manages(member, guild, cfg):
        return "requester_rights", True
    return None


async def fire(bot, guild_id: int, row: Dict[str, Any], lines: List[str], count: int,
               decision: Dict[str, Any], *, rng: Callable[[], float] = random.random
               ) -> Dict[str, Any]:
    from modules.shades import cached_settings
    from shades import is_available

    redis = getattr(bot, "redis", None)
    spec = ev.spec_for(row.get("event"))
    if spec is None or redis is None:
        decision["outcome"] = "not_allowed" if spec is None else "no_redis"
        return decision
    cd_key = f"shades:evt:cd:{row['id']}"
    try:
        if row.get("cooldown") and await _r(redis.exists(cd_key)):
            decision["outcome"] = "cooldown"
            return decision
    except Exception:  # noqa: BLE001
        decision["outcome"] = "redis"
        return decision
    if not ev.roll(int(row.get("chance") or 100), rng):
        decision["outcome"] = "chance"
        return decision
    guild = bot.get_guild(guild_id) if is_available(guild_id) else None
    cfg = cached_settings(bot, guild_id) if guild is not None else None
    channel = _channel(guild, row["channel_id"])
    refusal = await refusal_at_fire(bot, row, guild, channel, cfg)
    if refusal:
        reason, tell = refusal
        await _pause(bot, row, reason, tell_staff=tell, guild=guild)
        decision["outcome"] = f"paused_{reason}"
        return decision
    if confidential(bot, guild, spec, channel, {}) == "staff_only":
        # The staff channel changed or is gone: a staff event never goes elsewhere.
        await _pause(bot, row, "confidential", tell_staff=True, guild=guild)
        decision["outcome"] = "paused_confidential"
        return decision
    try:
        hour = int(time.time() // 3600)
        hkey = f"shades:evt:hour:{guild_id}:{spec.bare}:{hour}"
        used = await _r(redis.incr(hkey))
        if used == 1:
            await _r(redis.expire(hkey, 7200))
        if used > ev.MAX_FIRES_PER_EVENT_HOUR:
            decision["outcome"] = "hour_cap"       # dropped, never queued
            return decision
        if row.get("cooldown") and not await _r(redis.set(cd_key, "1", ex=int(row["cooldown"]),
                                                          nx=True)):
            decision["outcome"] = "cooldown"
            return decision
    except Exception:  # noqa: BLE001
        decision["outcome"] = "redis"
        return decision
    if not row.get("created_by"):
        # The shade's own subscription: an initiative (quiet hours, initiative budget).
        from shades import initiative
        settings = initiative.from_config(cfg)
        ts = time.time()
        if initiative.in_quiet_hours(settings.quiet_hours, ts):
            decision["outcome"] = "quiet_hours"
            return decision
        profile = settings.profile or initiative.PROFILES[initiative.DEFAULT_INTENSITY]
        if not await initiative.take_budget(bot, redis, profile, guild_id, row["channel_id"], ts):
            decision["outcome"] = "budget"
            return decision
    return await _turn(bot, redis, row, lines, count, decision)


async def _turn(bot, redis, row, lines, count, decision) -> Dict[str, Any]:
    from services import shades_service as svc
    from services.shades_wakeups import _perceived_for
    from shades import conversations as conv
    from shades import gate, perception

    llm = svc._llm(bot)
    if llm is None:
        decision["outcome"] = "no_llm"
        return decision
    tier = await svc._tier(llm, row["guild_id"])
    if tier is not None and tier >= gate.TIER_PAUSE:
        decision["outcome"] = "tier_pause"
        return decision
    ring = await perception.recent(redis, row["channel_id"])
    perceived = _perceived_for(bot, row, ring)
    attachment = conv.Attachment(None, "no", "channel")
    async with conv.turn(redis, f"event:{row['channel_id']}") as held:
        if not held:
            decision["outcome"] = "turn_running"
            return decision
        busy = await conv.busy_state(redis, row["channel_id"])
        verdict = gate.GateDecision(True, "event", gate.NONE)
        decision.update(svc._decision(perceived, attachment, None, [], busy=busy.busy))
        decision["trace_id"] = uuid.uuid4().hex
        turn = ev.EventTurn(note=ev.note_line(row, lines, count))
        await svc._full_turn(bot, redis, llm, perceived, attachment, [], busy, ring, tier,
                             verdict, decision, None, None, initiative=turn)
    outcome = decision.get("outcome")
    decision["outcome"] = f"event_{outcome}"
    decision["id"] = row["id"]
    repo = _repo(bot)
    try:
        if repo is not None:
            await repo.mark_fired(row["id"], row["guild_id"], str(outcome))
    except Exception:  # noqa: BLE001
        logger.debug("event subscription %s: mark_fired failed", row["id"])
    return decision


async def _pause(bot, row, reason: str, *, tell_staff: bool = False, guild=None) -> None:
    repo = _repo(bot)
    try:
        if repo is not None:
            await repo.update(row["id"], row["guild_id"], status="paused", paused_reason=reason)
    except Exception as exc:  # noqa: BLE001
        logger.debug("event subscription pause failed: %s", exc)
    await refresh_guild(bot, row["guild_id"])
    if tell_staff and guild is not None:
        try:
            from shades import staff_channel
            from utils.guild_language import guild_locale
            from utils.i18n import t

            locale = await guild_locale(bot, guild)
            text = t("shades.events.paused_staff", locale=locale, id=row["id"],
                     event=row["event"], channel=f"<#{row['channel_id']}>",
                     reason=t(f"shades.events.reasons.{reason}", locale=locale))
            posted = await staff_channel.report(bot, guild, text=text, topic=f"event:{row['id']}")
            if not posted.ok:
                logger.info("event subscription %s paused (%s), staff not told: %s",
                            row["id"], reason, posted.status)
        except Exception as exc:  # noqa: BLE001
            logger.debug("event subscription staff notice failed: %s", exc)


# --------------------------------------------------------------------------- #
# Action handlers
# --------------------------------------------------------------------------- #

async def _cfg(bot, guild_id: int):
    try:
        from modules.shades import get_settings
        return await get_settings(bot, guild_id)
    except Exception:  # noqa: BLE001
        return None


async def _moderate(ctx: ActionContext, note: str) -> Optional[ActionResult]:
    from services import shades_wakeups

    refusal = await shades_wakeups._moderate(ctx, note)
    if refusal is None:
        return None
    return _refused(str(refusal.reason_code or "text_refused").replace("wakeup_", "", 1))


def _channel_refusal(ctx: ActionContext, cfg, channel) -> Optional[ActionResult]:
    from utils.bot_permissions import channel_missing

    if channel is None or (cfg is not None and not cfg.perceives(
            channel.id, getattr(channel, "parent_id", None))):
        return _refused("channel")
    member = ctx.actor.member
    perms = channel.permissions_for(member) if member is not None else None
    if perms is None or not (perms.view_channel and perms.send_messages):
        return _refused("channel_rights")
    if channel_missing(channel, getattr(ctx.guild, "me", None), ["send_messages"]):
        return _refused("channel_bot")
    return None


def _target(ctx: ActionContext, channel_id):
    return ctx.channel if channel_id is None else _channel(ctx.guild, channel_id)


def _visibility_refusal(ctx, spec: ev.EventSpec, channel) -> Optional[ActionResult]:
    if spec.visibility != ev.STAFF:
        return None
    from shades import staff_channel
    settings = staff_channel.settings_of(ctx.bot, ctx.guild.id)
    staff_id = getattr(settings, "staff_channel_id", None)
    if not staff_id or channel is None or int(staff_id) != int(channel.id):
        return _refused("staff_only")
    return None


async def subscribe(ctx: ActionContext, params) -> ActionResult:
    repo = _repo(ctx.bot)
    if repo is None or ctx.actor.id is None:
        return _refused("unavailable")
    cfg = await _cfg(ctx.bot, ctx.guild.id)
    settings = ev.settings_of(cfg)
    if cfg is None or not settings.enabled:
        return _refused("disabled")
    spec = ev.spec_for(params.event)
    if spec is None:
        return _refused("not_allowed")
    requested = _manages(ctx.actor.member, ctx.guild, cfg)
    if not requested:
        if not settings.on_own:
            return _refused("rights")
        if spec.visibility != ev.PUBLIC:
            return _refused("own_public_only")
    try:
        filters = ev.normalize_filters(spec, params.filters)
    except ev.EventError as exc:
        return _refused(exc.code)
    if spec.module and not filters:
        return _refused("use_module")           # every arrival = the welcome module's job
    channel = _target(ctx, params.channel_id)
    refusal = _channel_refusal(ctx, cfg, channel) or _visibility_refusal(ctx, spec, channel)
    if refusal:
        return refusal
    cooldown = (params.cooldown_min * 60 if params.cooldown_min is not None
                else ev.DEFAULT_COOLDOWN_S)
    if not requested:
        cooldown = max(cooldown, ev.OWN_MIN_COOLDOWN_S)
    try:
        if await repo.count_active(ctx.guild.id) >= settings.max_subscriptions:
            return _refused("guild_cap")
    except Exception:  # noqa: BLE001
        return _refused("unavailable")
    refusal = await _moderate(ctx, params.note)
    if refusal:
        return refusal
    from services import shades_service
    try:
        row = await repo.create(
            guild_id=ctx.guild.id, shade_id=str(shades_service.shade_for(ctx.bot, ctx.guild.id).id),
            event=spec.key, filters=filters, channel_id=channel.id, note=params.note,
            chance=params.chance, cooldown=cooldown, aggregate=params.aggregate,
            created_by=ctx.actor.id if requested else ev.SHADE_AUTHOR,
            requested_by=ctx.requested_by or ctx.actor.id)
    except Exception:  # noqa: BLE001
        logger.exception("event subscription create failed (guild %s)", ctx.guild.id)
        return _refused("unavailable")
    await refresh_guild(ctx.bot, ctx.guild.id)
    return ActionResult("ok", done={"subscription_id": row["id"], "event": spec.key,
                                    "own": not requested},
                        data={**ev.describe(row), "visibility": spec.visibility})


async def _editable(ctx: ActionContext, sub_id: int, cfg):
    repo = _repo(ctx.bot)
    if repo is None or ctx.actor.id is None:
        return None, _refused("unavailable")
    try:
        row = await repo.get(sub_id, ctx.guild.id)
    except Exception:  # noqa: BLE001
        return None, _refused("unavailable")
    if row is None or row["status"] == "cancelled":
        return None, _refused("not_found")
    if not (_manages(ctx.actor.member, ctx.guild, cfg)
            or (row.get("created_by") and ctx.actor.id == row.get("created_by"))):
        return None, _refused("not_yours")
    return row, None


async def update(ctx: ActionContext, params) -> ActionResult:
    cfg = await _cfg(ctx.bot, ctx.guild.id)
    row, refusal = await _editable(ctx, params.id, cfg)
    if refusal:
        return refusal
    spec = ev.spec_for(row["event"])
    if spec is None:
        return _refused("not_allowed")
    fields: Dict[str, Any] = {}
    if params.filters is not None:
        try:
            fields["filters"] = ev.normalize_filters(spec, params.filters)
        except ev.EventError as exc:
            return _refused(exc.code)
        if spec.module and not fields["filters"]:
            return _refused("use_module")
    if params.channel_id is not None and params.channel_id != row["channel_id"]:
        channel = _target(ctx, params.channel_id)
        refusal = _channel_refusal(ctx, cfg, channel) or _visibility_refusal(ctx, spec, channel)
        if refusal:
            return refusal
        fields["channel_id"] = channel.id
    if params.chance is not None:
        fields["chance"] = params.chance
    if params.cooldown_min is not None:
        fields["cooldown"] = params.cooldown_min * 60
        if not row.get("created_by"):
            fields["cooldown"] = max(fields["cooldown"], ev.OWN_MIN_COOLDOWN_S)
    if params.aggregate is not None:
        fields["aggregate"] = params.aggregate
    if params.note is not None:
        refusal = await _moderate(ctx, params.note)
        if refusal:
            return refusal
        fields["note"] = params.note
    if not fields:
        return _refused("nothing_to_change")
    try:
        new = await _repo(ctx.bot).update(row["id"], ctx.guild.id, **fields)
    except Exception:  # noqa: BLE001
        return _refused("unavailable")
    await refresh_guild(ctx.bot, ctx.guild.id)
    return ActionResult("ok", done={"subscription_id": row["id"], "changed": sorted(fields)},
                        data=ev.describe(new))


async def unsubscribe(ctx: ActionContext, params) -> ActionResult:
    cfg = await _cfg(ctx.bot, ctx.guild.id)
    row, refusal = await _editable(ctx, params.id, cfg)
    if refusal:
        return refusal
    try:
        await _repo(ctx.bot).update(row["id"], ctx.guild.id, status="cancelled")
    except Exception:  # noqa: BLE001
        return _refused("unavailable")
    await refresh_guild(ctx.bot, ctx.guild.id)
    return ActionResult("ok", done={"subscription_id": row["id"]}, data={"cancelled": row["id"]})


async def list(ctx: ActionContext, params) -> ActionResult:  # noqa: A001 - action verb
    repo = _repo(ctx.bot)
    if repo is None:
        return _refused("unavailable")
    try:
        rows = await repo.list_guild(ctx.guild.id)
    except Exception:  # noqa: BLE001
        return _refused("unavailable")
    return ActionResult("ok", data={"subscriptions": [ev.describe(r) for r in rows],
                                    "allowed_events": {k: s.visibility
                                                       for k, s in ev.WHITELIST.items()}})


# --------------------------------------------------------------------------- #
# /config (admins: pause / resume, delete)
# --------------------------------------------------------------------------- #

async def admin_set_status(bot, guild_id: int, sub_id: int, status: str) -> bool:
    repo = _repo(bot)
    if repo is None or status not in ("cancelled", "paused", "active"):
        return False
    try:
        row = await repo.get(sub_id, guild_id)
        if row is None or row["status"] == "cancelled":
            return False
        await repo.update(sub_id, guild_id, status=status,
                          paused_reason="admin" if status == "paused" else None)
    except Exception:  # noqa: BLE001
        logger.exception("event subscription status change failed")
        return False
    await refresh_guild(bot, guild_id)
    return True
