"""Initiatives, wired (PLAN §4.2-§4.5, P2-10): the funnel of ``shades/initiative.py``
run against Redis, the gateway and Discord, then the act.

Imported on first use only: ``services/shades_service.py::on_message`` calls
:func:`consider` when ``initiative.enabled`` is true in the cached config, and
the listener's sweep loop (``cogs/shades.py``) calls :func:`sweep` for the
"question left unanswered" and "dead channel" kinds.

The act, once the budget is taken:

- ``react``: one reaction on the message (Unicode, or an emoji of this server),
  no further model call;
- ``dispute``: a short code-written note in the staff channel
  (``shades/staff_channel.py``), never a sanction, nothing in the channel;
- ``rebound`` / ``unanswered`` / ``return`` / ``revive``: a full turn under the
  conversation's turn lock (``shades_service._full_turn(..., initiative=)``):
  no requester, so the Guard refuses every write but blocking; no memory, the
  current channel's context only.

Never raises: one failure costs that initiative only (rule 13).
"""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any, Dict, List, Optional

from shades import initiative

logger = logging.getLogger("moddy.services.shades_initiative")

#: Guilds swept per loop iteration, channels per guild (bounded work).
SWEEP_MAX_CHANNELS = 25


def _metric(bot, guild_id: int, step: str) -> None:
    from shades import metrics
    metrics._incr(bot, "shades.initiatives", guild_id, step=step)


def _stop(bot, decision: Dict[str, Any], step: str) -> Dict[str, Any]:
    decision["outcome"] = f"initiative_{step}"
    if step not in ("off", "channel", "direct_exchange"):   # the common, free refusals
        _metric(bot, decision["guild_id"], step)
    logger.debug("shades initiative: %s", decision)
    return decision


def _config(bot, guild_id: int):
    try:
        from modules.shades import cached_settings
        return cached_settings(bot, guild_id)
    except Exception:  # noqa: BLE001
        return None


def _staff_possible(bot, guild, channel, settings: "initiative.Settings") -> bool:
    if not settings.staff_channel_id:
        return False
    from shades import staff_channel
    staff = staff_channel.staff_channel(guild, settings.staff_channel_id)
    return staff is not None and staff_channel.may_carry(staff, channel)


async def _local(bot, redis, cfg, settings, perceived, *, now) -> Optional[str]:
    """Steps 1 (the free funnel); returns the refusal or None."""
    from services import shades_service as svc
    from shades import conversations as conv

    busy = await conv.busy_state(redis, perceived.channel_id)
    reason = initiative.local_refusal(
        settings, perceived, bot_user_id=svc._bot_id(bot),
        confidential=cfg.is_confidential(perceived.channel_id, perceived.thread_parent_id),
        busy=not busy.initiatives_allowed, observed=svc.is_observed(perceived.guild_id), now=now)
    if reason:
        return reason
    if await initiative.cooling_down(redis, perceived.guild_id, perceived.channel_id):
        return "cooldown"
    return None


async def consider(bot, perceived, attachment, *, now: Optional[float] = None) -> Dict[str, Any]:
    """A message that did not call the shade, on a server with initiatives on."""
    decision: Dict[str, Any] = {"initiative": True, "guild_id": perceived.guild_id,
                                "channel_id": perceived.channel_id,
                                "message_id": perceived.message_id}
    try:
        return await _consider(bot, perceived, attachment, decision, now=now)
    except Exception:  # noqa: BLE001 - an initiative never breaks anything else
        logger.exception("Shades initiative failed in channel %s", perceived.channel_id)
        return _stop(bot, decision, "crashed")


async def _consider(bot, perceived, attachment, decision, *, now) -> Dict[str, Any]:
    redis = getattr(bot, "redis", None)
    cfg = _config(bot, perceived.guild_id)
    if redis is None or cfg is None:
        return _stop(bot, decision, "off")
    settings = initiative.from_config(cfg)
    if not settings.active:
        return _stop(bot, decision, "off")
    absent = await initiative.absent_for(redis, perceived.guild_id, perceived.author_id, now)
    reason = await _local(bot, redis, cfg, settings, perceived, now=now)
    if reason:
        return _stop(bot, decision, reason)
    allowed = ["rebound", "react"]
    hints: Dict[str, Any] = {}
    if absent is not None and absent >= initiative.RETURN_AFTER_S:
        allowed.append("return")
        hints["author_away_days"] = int(absent // 86400)
    return await act_on(bot, redis, settings, perceived, attachment, decision,
                        allowed=allowed, hints=hints, now=now)


async def act_on(bot, redis, settings, perceived, attachment, decision, *, allowed: List[str],
                 hints: Dict[str, Any], now: Optional[float]) -> Dict[str, Any]:
    """Steps 1 (content) to 5 for one candidate message."""
    from services import shades_service as svc
    from shades import gate, perception, safety

    checked = await safety.check_input(bot, perceived)
    reason = initiative.content_refusal(checked, checked.text or perceived.content)
    if reason:
        return _stop(bot, decision, reason)
    ring = await perception.recent(redis, perceived.channel_id)
    bot_id = svc._bot_id(bot)
    exchange = gate.in_exchange(ring, perceived, bot_user_id=bot_id)
    needed = initiative.threshold(settings.intensity, exchange=exchange)
    decision.update(exchange=exchange, threshold=needed)
    if needed is None:
        return _stop(bot, decision, "exchange")
    llm = svc._llm(bot)
    if llm is None:
        return _stop(bot, decision, "no_llm")
    tier = await svc._tier(llm, perceived.guild_id)
    if tier is not None and tier >= gate.TIER_MINIMUM:
        return _stop(bot, decision, "tier")   # minimum / pause: answers only when called
    guild, channel = svc._channel(bot, perceived)
    if channel is None:
        return _stop(bot, decision, "channel")
    if "rebound" in allowed and _staff_possible(bot, guild, channel, settings):
        allowed = allowed + ["dispute"]
    profile = settings.profile
    if not await initiative.claim_evaluation(redis, profile, perceived.guild_id,
                                             perceived.channel_id, now):
        return _stop(bot, decision, "eval_cooldown")
    decision["trace_id"] = uuid.uuid4().hex
    shade = svc.shade_for(bot, perceived.guild_id)
    try:
        evaluation = await initiative.evaluate(
            llm, ring, perceived, name=shade.name, allowed=allowed, bot_user_id=bot_id,
            hints=hints, correlation_id=decision["trace_id"])
    except Exception as exc:  # noqa: BLE001 - provider down, timeout, bad JSON → silence
        logger.info("Shades initiative evaluation failed (%s)", type(exc).__name__)
        return _stop(bot, decision, "eval_error")
    decision["evaluation"] = {"score": evaluation.score, "kind": evaluation.kind}
    _metric(bot, perceived.guild_id, "evaluated")
    if evaluation.kind == "none" or evaluation.score < needed:
        return _stop(bot, decision, "score_low")
    if not await initiative.take_budget(bot, redis, profile, perceived.guild_id,
                                        perceived.channel_id, now):
        return _stop(bot, decision, "budget")
    _metric(bot, perceived.guild_id, f"kind_{evaluation.kind}")
    if evaluation.kind == "react":
        return await _react(bot, guild, channel, perceived, evaluation, decision)
    if evaluation.kind == "dispute":
        return await _dispute(bot, guild, channel, perceived, decision)
    return await _speak(bot, redis, llm, perceived, attachment, ring, tier, evaluation,
                        checked, decision)


async def _react(bot, guild, channel, perceived, evaluation, decision) -> Dict[str, Any]:
    import discord
    from shades.native_actions import resolve_emoji
    from utils.bot_permissions import channel_missing

    emoji = resolve_emoji(guild, evaluation.emoji or "")
    if emoji is None or channel_missing(channel, getattr(guild, "me", None),
                                        ["add_reactions", "read_message_history"]):
        return _stop(bot, decision, "react_impossible")
    try:
        await channel.get_partial_message(perceived.message_id).add_reaction(emoji)
    except discord.HTTPException as exc:
        logger.debug("initiative reaction refused: %s", exc)
        return _stop(bot, decision, "react_impossible")
    decision["outcome"] = "initiative_react"
    return decision


async def _dispute(bot, guild, channel, perceived, decision) -> Dict[str, Any]:
    """A code-written heads-up (a link, no quote): nothing the staff cannot already read."""
    from shades import staff_channel
    from utils.guild_language import guild_locale
    from utils.i18n import t

    locale = await guild_locale(bot, guild)
    link = (f"https://discord.com/channels/{perceived.guild_id}/{perceived.channel_id}/"
            f"{perceived.message_id}")
    text = t("shades.staff.dispute", locale=locale, channel=f"<#{perceived.channel_id}>",
             link=link)
    posted = await staff_channel.report(bot, guild, text=text,
                                        topic=f"dispute:{perceived.channel_id}", source=channel)
    decision["outcome"] = f"initiative_dispute_{posted.status}"
    return decision


async def _speak(bot, redis, llm, perceived, attachment, ring, tier, evaluation, checked,
                 decision) -> Dict[str, Any]:
    from services import shades_service as svc
    from shades import conversations as conv
    from shades import gate

    key = conv.turn_key(attachment, perceived.channel_id, perceived.author_id)
    async with conv.turn(redis, key) as held:
        if not held:
            return _stop(bot, decision, "turn_running")
        busy = await conv.busy_state(redis, perceived.channel_id)
        verdict = gate.GateDecision(True, "initiative", gate.NONE)
        decision.update(svc._decision(perceived, attachment, None, [], busy=busy.busy))
        decision["initiative"] = evaluation.kind
        await svc._full_turn(bot, redis, llm, perceived, attachment, [], busy, ring, tier,
                             verdict, decision, checked, None, initiative=evaluation)
    decision["outcome"] = f"initiative_{decision.get('outcome')}"
    return decision


# --------------------------------------------------------------------------- #
# The sweep: a question left unanswered, a dead channel (cogs/shades.py loop)
# --------------------------------------------------------------------------- #

async def sweep(bot, *, now: Optional[float] = None) -> List[Dict[str, Any]]:
    """One pass over the servers with initiatives on. Never raises."""
    import config
    from services import shades_service as svc

    redis = getattr(bot, "redis", None)
    if redis is None or not getattr(config, "SHADES_ENABLED", False):
        return []
    out: List[Dict[str, Any]] = []
    for guild_id in list(getattr(config, "SHADES_GUILD_IDS", ()) or ()):
        try:
            if not svc._initiatives_on(bot, guild_id):
                continue
            out.extend(await _sweep_guild(bot, redis, guild_id, now=now))
        except Exception:  # noqa: BLE001 - one guild costs that guild only
            logger.exception("Shades initiative sweep failed for guild %s", guild_id)
    return out


async def _sweep_guild(bot, redis, guild_id: int, *, now) -> List[Dict[str, Any]]:
    from services import shades_service as svc
    from shades import conversations as conv
    from shades import perception

    cfg = _config(bot, guild_id)
    settings = initiative.from_config(cfg) if cfg is not None else None
    if settings is None or not settings.active:
        return []
    now = time.time() if now is None else now
    channels = list(dict.fromkeys(list(settings.channels)
                                  + await perception.ring_channels(redis, guild_id)))
    out = []
    for channel_id in channels[:SWEEP_MAX_CHANNELS]:
        ring = await perception.recent(redis, channel_id)
        candidate = initiative.sweep_candidate(ring, settings=settings,
                                               bot_user_id=svc._bot_id(bot), now=now)
        if candidate is None:
            continue
        kind, message = candidate
        if kind == "revive":
            try:
                if not await redis.set(initiative.revive_key(channel_id), "1",
                                       ex=initiative.REVIVE_PER_CHANNEL_S, nx=True):
                    continue
            except Exception:  # noqa: BLE001
                continue
        decision = {"initiative": True, "guild_id": guild_id, "channel_id": channel_id,
                    "message_id": message.message_id, "sweep": kind}
        reason = await _local(bot, redis, cfg, settings, message, now=now)
        if reason:
            out.append(_stop(bot, decision, reason))
            continue
        attachment = conv.Attachment(None, "no", "channel")
        hints = {"situation": ("the last message is a question nobody answered"
                               if kind == "unanswered"
                               else "the channel has been silent for hours")}
        out.append(await act_on(bot, redis, settings, message, attachment, decision,
                                allowed=[kind], hints=hints, now=now))
    return out
