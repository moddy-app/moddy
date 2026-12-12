"""Scheduled wake-ups, wired (PLAN §4.2 bis, P2-12): action handlers, sweep, fire.

Imported on first use only (``shades/native_actions.py`` handlers, the sweep
loop of ``cogs/shades.py``). Rules and pure planning: ``shades/wakeups.py``;
storage: ``bot.db.wakeups`` (``db/repositories/shade_wakeups.py``).

At fire time, nothing is kept from creation but the text: the code re-checks
everything (no stored authorization, PLAN §4.2 bis):

- the shade is still on and wake-ups enabled, the guild not suspended,
  the channel still perceived and writable → else the wake-up is paused;
- the requester is still a member, not blocked, not opted out, and (for a
  ``requested`` wake-up) still has *Manage Server* → else a recurring one is
  paused and the staff told (staff channel when one is set, else the log only);
- the shade's own wake-up counts as an initiative: quiet hours and the
  initiative budget;
- then one turn in the channel, through P2-10's turn with no requester
  (``shades_service._full_turn(..., initiative=WakeupTurn)``): reads only, the
  note quoted as data, the turn may stay silent if the matter is settled.

Never raises: one wake-up costs that wake-up only (rule 13).
"""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from actions.spec import ActionContext, ActionResult
from shades import wakeups as wk

logger = logging.getLogger("moddy.services.shades_wakeups")

MODERATION_TIMEOUT_S = 8.0


def _repo(bot):
    return getattr(getattr(bot, "db", None), "wakeups", None)


def _refused(code: str) -> ActionResult:
    return ActionResult.refused(f"wakeup_{code}")


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def _cfg(bot, guild_id: int):
    try:
        from modules.shades import get_settings
        return await get_settings(bot, guild_id)
    except Exception:  # noqa: BLE001
        return None


def _manages(member) -> bool:
    perms = getattr(member, "guild_permissions", None)
    return bool(getattr(perms, "manage_guild", False))


async def timezone_for(bot, guild_id: int, user_id: Optional[int], cfg=None) -> str:
    """The requester's ``/preferences`` timezone, else the server's (its quiet
    hours zone, the only server zone stored), else UTC. Never raises."""
    from shades import recurrence

    candidates: List[Optional[str]] = []
    db = getattr(bot, "db", None)
    if user_id and db is not None and hasattr(db, "get_user"):
        try:
            data = await asyncio.wait_for(db.get_user(user_id), timeout=3.0)
            candidates.append(((data or {}).get("data") or {}).get("reminder_timezone"))
        except Exception as exc:  # noqa: BLE001
            logger.debug("wake-up timezone lookup failed: %s", exc)
    if cfg is not None:
        from shades import initiative
        quiet = initiative.from_config(cfg).quiet_hours
        candidates.append(quiet.tz if quiet else None)
    for name in candidates:
        if name:
            try:
                recurrence.zone(name)
                return name
            except recurrence.RecurrenceError:
                continue
    return "UTC"


async def _moderate(ctx: ActionContext, note: str) -> Optional[ActionResult]:
    """The note is checked like a shade's output, fail-closed (PLAN §8.4)."""
    from shades import safety

    gateway = getattr(ctx.bot, "gateway", None)
    llm = getattr(gateway, "llm", None)
    try:
        if llm is not None and not gateway.llm_available():
            llm = None
    except Exception:  # noqa: BLE001
        llm = None
    try:
        verdict = await asyncio.wait_for(safety.check_output(
            llm, note, guild_id=ctx.guild.id, user_id=ctx.actor.id, correlation_id=ctx.turn_id),
            timeout=MODERATION_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        return _refused("moderation_unavailable")
    if not verdict.allowed:
        return _refused("moderation_unavailable" if verdict.reason == "moderation_unavailable"
                        else "text_refused")
    if (verdict.text or "").strip() != note.strip():
        return _refused("text_refused")   # links / mentions / personal data inside
    return None


def _target_channel(ctx: ActionContext, channel_id: Optional[int]):
    if channel_id is None:
        return ctx.channel
    getter = (getattr(ctx.guild, "get_channel_or_thread", None)
              or getattr(ctx.guild, "get_channel", None))
    return getter(int(channel_id)) if callable(getter) else None


def _channel_refusal(ctx: ActionContext, cfg, channel) -> Optional[ActionResult]:
    from utils.bot_permissions import channel_missing

    if channel is None:
        return _refused("channel")
    parent = getattr(channel, "parent_id", None)
    if cfg is not None and not cfg.perceives(channel.id, parent):
        return _refused("channel")
    member = ctx.actor.member
    perms = channel.permissions_for(member) if member is not None else None
    if perms is None or not (perms.view_channel and perms.send_messages):
        return _refused("channel_rights")
    if channel_missing(channel, getattr(ctx.guild, "me", None), ["send_messages"]):
        return _refused("channel_bot")
    return None


def _params_when(params) -> Dict[str, Any]:
    return {"in_minutes": params.in_minutes, "at": params.at,
            "repeat": params.repeat.model_dump() if params.repeat is not None else None}


def _understood(row: Dict[str, Any]) -> Dict[str, Any]:
    return {**wk.summary(row), "understood": wk.local_text(row["next_fire_at"], row["timezone"]),
            "say": "Repeat the understood date, time and timezone to the member."}


# --------------------------------------------------------------------------- #
# Action handlers
# --------------------------------------------------------------------------- #

async def schedule(ctx: ActionContext, params) -> ActionResult:
    repo = _repo(ctx.bot)
    if repo is None or ctx.actor.id is None:
        return _refused("unavailable")
    cfg = await _cfg(ctx.bot, ctx.guild.id)
    enabled, max_pending = wk.settings_of(cfg)
    if not enabled:
        return _refused("disabled")
    channel = _target_channel(ctx, params.channel_id)
    refusal = _channel_refusal(ctx, cfg, channel)
    if refusal:
        return refusal
    requested = _manages(ctx.actor.member)
    if params.repeat is not None and not requested:
        return _refused("recurring_rights")   # only someone with Manage Server
    tz_name = await timezone_for(ctx.bot, ctx.guild.id, ctx.actor.id, cfg)
    try:
        kind, when, rule = wk.plan_new(**_params_when(params), tz_name=tz_name)
    except wk.WakeupError as exc:
        return _refused(exc.code)
    try:
        if await repo.count_active(ctx.guild.id) >= max_pending:
            return _refused("guild_cap")
        if await repo.count_active(ctx.guild.id, channel.id) >= wk.MAX_PER_CHANNEL:
            return _refused("channel_cap")
    except Exception:  # noqa: BLE001
        return _refused("unavailable")
    refusal = await _moderate(ctx, params.note)
    if refusal:
        return refusal
    from services import shades_service
    try:
        row = await repo.create(
            guild_id=ctx.guild.id, channel_id=channel.id,
            shade_id=str(shades_service.shade_for(ctx.bot, ctx.guild.id).id),
            created_by=ctx.actor.id if requested else wk.SHADE_AUTHOR,
            requested_by=ctx.requested_by or ctx.actor.id, note=params.note, kind=kind,
            next_fire_at=when, timezone=tz_name, recurrence=rule)
    except Exception:  # noqa: BLE001
        logger.exception("wake-up create failed (guild %s)", ctx.guild.id)
        return _refused("unavailable")
    return ActionResult("ok", done={"wakeup_id": row["id"], "kind": kind, "own": not requested},
                        data=_understood(row))


async def _editable(ctx: ActionContext, wakeup_id: int):
    """The row if this requester may change it (its creator, or Manage Server)."""
    repo = _repo(ctx.bot)
    if repo is None or ctx.actor.id is None:
        return None, _refused("unavailable")
    try:
        row = await repo.get(wakeup_id, ctx.guild.id)
    except Exception:  # noqa: BLE001
        return None, _refused("unavailable")
    if row is None or row["status"] in ("done", "cancelled"):
        return None, _refused("not_found")
    if not (_manages(ctx.actor.member) or ctx.actor.id in (row.get("created_by"),
                                                            row.get("requested_by"))):
        return None, _refused("not_yours")
    return row, None


async def update(ctx: ActionContext, params) -> ActionResult:
    row, refusal = await _editable(ctx, params.id)
    if refusal:
        return refusal
    cfg = await _cfg(ctx.bot, ctx.guild.id)
    fields: Dict[str, Any] = {}
    if params.channel_id is not None and params.channel_id != row["channel_id"]:
        channel = _target_channel(ctx, params.channel_id)
        refusal = _channel_refusal(ctx, cfg, channel)
        if refusal:
            return refusal
        fields["channel_id"] = channel.id
    when = _params_when(params)
    if any(v is not None for v in when.values()):
        if when["repeat"] is not None and not row.get("created_by"):
            return _refused("recurring_rights")   # the shade's own stay one-shot
        if when["repeat"] is not None and not _manages(ctx.actor.member):
            return _refused("recurring_rights")
        try:
            kind, nxt, rule = wk.plan_new(**when, tz_name=row["timezone"])
        except wk.WakeupError as exc:
            return _refused(exc.code)
        fields.update(kind=kind, next_fire_at=nxt, recurrence=rule)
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
    return ActionResult("ok", done={"wakeup_id": row["id"], "changed": sorted(fields)},
                        data=_understood(new))


async def cancel(ctx: ActionContext, params) -> ActionResult:
    row, refusal = await _editable(ctx, params.id)
    if refusal:
        return refusal
    try:
        await _repo(ctx.bot).update(row["id"], ctx.guild.id, status="cancelled")
    except Exception:  # noqa: BLE001
        return _refused("unavailable")
    return ActionResult("ok", done={"wakeup_id": row["id"]}, data={"cancelled": row["id"]})


async def list(ctx: ActionContext, params) -> ActionResult:  # noqa: A001 - action verb
    repo = _repo(ctx.bot)
    if repo is None:
        return _refused("unavailable")
    try:
        rows = await repo.list_guild(ctx.guild.id)
    except Exception:  # noqa: BLE001
        return _refused("unavailable")
    return ActionResult("ok", data={"wakeups": [wk.summary(r) for r in rows]})


# --------------------------------------------------------------------------- #
# Sweep and fire
# --------------------------------------------------------------------------- #

async def sweep(bot, *, now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """One pass: claim the due wake-ups (once, SKIP LOCKED) and fire each. Never raises."""
    repo = _repo(bot)
    if repo is None:
        return []
    now = now or _now()
    try:
        claimed = await repo.claim_due(now, wk.SWEEP_BATCH, wk.plan_after_fire)
    except Exception:  # noqa: BLE001 - Postgres down: the feature only (rule 13)
        logger.warning("Shades wake-up sweep could not claim (database)")
        return []
    out = []
    for row, fire_plan in claimed:
        try:
            out.append(await fire(bot, row, fire_plan, now=now))
        except Exception:  # noqa: BLE001 - one wake-up costs that wake-up only
            logger.exception("Shades wake-up %s failed", row.get("id"))
            out.append({"id": row.get("id"), "outcome": "crashed"})
    return out


async def _pause(bot, row, reason: str, *, tell_staff: bool = False, guild=None) -> None:
    """A recurring wake-up is paused; a one-shot was already closed by the claim."""
    repo = _repo(bot)
    try:
        if row.get("kind") == "recurring":
            await repo.update(row["id"], row["guild_id"], status="paused", paused_reason=reason)
        else:
            await repo.update(row["id"], row["guild_id"], last_outcome=reason)
    except Exception as exc:  # noqa: BLE001
        logger.debug("wake-up pause failed: %s", exc)
    if tell_staff and guild is not None and row.get("kind") == "recurring":
        try:
            from shades import staff_channel
            from utils.guild_language import guild_locale
            from utils.i18n import t

            locale = await guild_locale(bot, guild)
            text = t("shades.wakeups.paused_staff", locale=locale, id=row["id"],
                     channel=f"<#{row['channel_id']}>",
                     reason=t(f"shades.wakeups.reasons.{reason}", locale=locale))
            posted = await staff_channel.report(bot, guild, text=text,
                                                topic=f"wakeup:{row['id']}")
            if not posted.ok:
                logger.info("wake-up %s paused (%s), staff not told: %s", row["id"], reason,
                            posted.status)
        except Exception as exc:  # noqa: BLE001
            logger.debug("wake-up staff notice failed: %s", exc)


async def _member(guild, user_id: int):
    if not user_id:
        return None
    member = guild.get_member(user_id) if hasattr(guild, "get_member") else None
    if member is None and hasattr(guild, "fetch_member"):
        try:
            member = await guild.fetch_member(user_id)
        except Exception:  # noqa: BLE001 - left, or Discord down: treated as gone
            member = None
    return member


async def refusal_at_fire(bot, row, guild, channel, cfg) -> Optional[tuple]:
    """``(reason, tell_staff)`` when the wake-up may not fire now, else None."""
    from shades import blocks, privacy
    from utils.bot_permissions import channel_missing

    enabled, _ = wk.settings_of(cfg) if cfg is not None else (False, 0)
    if cfg is None or not enabled or guild is None:
        return "shade_off", False
    if await blocks.is_guild_suspended(row["guild_id"], bot=bot):
        return "suspended", False
    if channel is None or not cfg.perceives(channel.id, getattr(channel, "parent_id", None)) \
            or channel_missing(channel, getattr(guild, "me", None), ["send_messages"]):
        return "channel", True
    requester_id = row.get("requested_by") or row.get("created_by")
    member = await _member(guild, requester_id)
    if member is None:
        return "requester_gone", True
    if await blocks.is_blocked(member.id, row["guild_id"], bot=bot) \
            or await privacy.is_opted_out(member.id, row["guild_id"], bot=bot):
        return "requester_blocked", True
    if row.get("created_by") and not _manages(member):
        return "requester_rights", True
    perms = channel.permissions_for(member)
    if not (perms.view_channel and perms.send_messages):
        return "requester_rights", True
    return None


async def fire(bot, row: Dict[str, Any], fire_plan, *, now: Optional[datetime] = None
               ) -> Dict[str, Any]:
    decision: Dict[str, Any] = {"id": row["id"], "guild_id": row["guild_id"],
                                "channel_id": row["channel_id"], "late_s": fire_plan.late_s}
    if not fire_plan.fire:
        decision["outcome"] = fire_plan.outcome       # missed / skipped, nothing said
        return decision
    from shades import is_available

    guild = bot.get_guild(row["guild_id"]) if is_available(row["guild_id"]) else None
    cfg = await _cfg(bot, row["guild_id"]) if guild is not None else None
    getter = (getattr(guild, "get_channel_or_thread", None) or getattr(guild, "get_channel", None)
              if guild is not None else None)
    channel = getter(row["channel_id"]) if callable(getter) else None
    refusal = await refusal_at_fire(bot, row, guild, channel, cfg)
    if refusal:
        reason, tell = refusal
        await _pause(bot, row, reason, tell_staff=tell, guild=guild)
        decision["outcome"] = f"paused_{reason}"
        return decision
    redis = getattr(bot, "redis", None)
    if redis is None:
        decision["outcome"] = "no_redis"
        return decision
    if not row.get("created_by"):
        # The shade's own: an initiative (quiet hours, initiative budget).
        from shades import initiative
        settings = initiative.from_config(cfg)
        ts = (now or _now()).timestamp()
        if initiative.in_quiet_hours(settings.quiet_hours, ts):
            decision["outcome"] = "quiet_hours"
            await _pause(bot, row, "quiet_hours")
            return decision
        profile = settings.profile or initiative.PROFILES[initiative.DEFAULT_INTENSITY]
        if not await initiative.take_budget(bot, redis, profile, row["guild_id"],
                                            row["channel_id"], ts):
            decision["outcome"] = "budget"
            await _pause(bot, row, "budget")
            return decision
    return await _turn(bot, redis, row, fire_plan, decision)


def _perceived_for(bot, row, ring):
    """The channel's last message (what was said since), else a placeholder."""
    from shades.perception import PerceivedMessage

    if ring:
        return max(ring, key=lambda m: m.created_at)
    return PerceivedMessage(message_id=0, channel_id=row["channel_id"], guild_id=row["guild_id"],
                            author_id=0, author_name="", content="",
                            created_at=int(time.time() * 1000), channel_kind="text")


async def _turn(bot, redis, row, fire_plan, decision) -> Dict[str, Any]:
    from services import shades_service as svc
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
    key = f"wakeup:{row['channel_id']}"
    async with conv.turn(redis, key) as held:
        if not held:
            decision["outcome"] = "turn_running"
            return decision
        busy = await conv.busy_state(redis, row["channel_id"])
        verdict = gate.GateDecision(True, "wakeup", gate.NONE)
        decision.update(svc._decision(perceived, attachment, None, [], busy=busy.busy))
        decision["trace_id"] = uuid.uuid4().hex
        turn = wk.WakeupTurn(note=wk.note_line(row, late_s=fire_plan.late_s))
        await svc._full_turn(bot, redis, llm, perceived, attachment, [], busy, ring, tier,
                             verdict, decision, None, None, initiative=turn)
    decision["outcome"] = f"wakeup_{decision.get('outcome')}"
    decision["id"] = row["id"]
    return decision


# --------------------------------------------------------------------------- #
# /config (admins: list, pause / resume, delete)
# --------------------------------------------------------------------------- #

async def admin_set_status(bot, guild_id: int, wakeup_id: int, status: str) -> bool:
    """``cancelled`` / ``paused`` / ``active`` from the panel (Manage Server already
    checked by /config). Resuming recomputes the next occurrence from now."""
    repo = _repo(bot)
    if repo is None or status not in ("cancelled", "paused", "active"):
        return False
    try:
        row = await repo.get(wakeup_id, guild_id)
        if row is None or row["status"] in ("done", "cancelled"):
            return False
        fields: Dict[str, Any] = {"status": status, "paused_reason": None}
        if status == "paused":
            fields["paused_reason"] = "admin"
        if status == "active" and row.get("recurrence"):
            from shades import recurrence
            nxt = recurrence.next_after(row["recurrence"], row["timezone"], _now(),
                                        fired=row.get("fire_count") or 0)
            if nxt is None:
                fields["status"] = "done"
            else:
                fields["next_fire_at"] = nxt
        elif status == "active" and row["next_fire_at"] <= _now():
            fields["status"] = "done"            # a one-shot whose time has passed
        await repo.update(wakeup_id, guild_id, **fields)
        return True
    except Exception:  # noqa: BLE001
        logger.exception("wake-up status change failed")
        return False
