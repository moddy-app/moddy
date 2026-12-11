"""Server triggers, wired (PLAN §4.1, P2-11): firing on a message, and the
handlers of the trigger actions (``shades/trigger_actions.py``).

Imported on first use only: by the listener (``cogs/shades.py``) when the
cached config holds ``triggers`` and the shade's name did not wake it, or on a
mention / reply wake (nickname counting), and by the actions' handlers.

Firing (:func:`on_candidate`), in this order, every check before the draw:

1. the server's matcher finds the triggers in the message (position rules);
2. never in a confidential channel, the shade's staff channel or a channel
   named like a staff channel, an open ticket (``bot.tickets``) — the listener
   already skipped ignored / blind channels, opted-out and blocked members;
3. per trigger: cooldowns (channel, member), the per-channel hourly cap and
   the "serious conversation" flag for replies (Redis; down = nothing fires);
4. the draw (``triggers.roll``, in the code), then the cooldowns are claimed;
5. a wake word → ``shades_service.on_wake`` with a ``trigger`` signal (the
   gate still decides, the note reaches the turn as data); a reply → sent by
   the code, plain text, no mention, no AI call.

A message that fires nothing (or only a reply) still goes through
``shades_service.on_message`` (attention, conversation, initiatives).

Never raises on the message path (rule 13).
"""

from __future__ import annotations

import asyncio
import dataclasses
import itertools
import logging
import random
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from actions.spec import ActionContext, ActionResult
from shades import triggers

logger = logging.getLogger("moddy.services.shades_triggers")

MODULE_ID = "shades"
DB_TIMEOUT_S = 5.0
MODERATION_TIMEOUT_S = 8.0
HISTORY_LIMIT = 200
HISTORY_TIMEOUT_S = 5.0
#: The frequency test reads the channel history when the rings hold fewer messages.
RING_ENOUGH = 100
MEMBER_SCAN_MAX = 20000
CHANGE_IDS = ("triggers.add", "triggers.update", "triggers.remove", "wake_words.add",
              "wake_words.remove", "triggers.add_own")


def _settings(bot, guild_id: int):
    try:
        from modules.shades import cached_settings
        return cached_settings(bot, guild_id)
    except Exception:  # noqa: BLE001
        return None


def _shade_names(bot, guild_id: int) -> Tuple[str, ...]:
    from services import shades_service
    return shades_service.shade_for(bot, guild_id).wake_names()


# --------------------------------------------------------------------------- #
# Firing
# --------------------------------------------------------------------------- #

def excluded(bot, settings, guild, channel, perceived) -> Optional[str]:
    """Why no trigger may fire in this channel, or None."""
    parent = perceived.thread_parent_id
    if settings.is_confidential(perceived.channel_id, parent):
        return "confidential"
    staff = (getattr(settings, "model_extra", None) or {}).get("staff_channel")
    if staff and str(staff) in (str(perceived.channel_id), str(parent)):
        return "staff"
    from shades.confidentiality import looks_like_staff
    if looks_like_staff(getattr(channel, "name", None)):
        return "staff"
    tickets = getattr(bot, "tickets", None)
    if tickets is not None:
        try:
            if any(tickets.is_open_ticket_channel(c) for c in (perceived.channel_id, parent) if c):
                return "ticket"
        except Exception:  # noqa: BLE001 - doubt = no trigger
            return "ticket"
    return None


async def fire(bot, settings, perceived, hits, *, now: Optional[float] = None,
               rng: Callable[[], float] = random.random) -> str:
    """Try the hits (wake words first); returns what happened."""
    now = time.time() if now is None else now
    guild = bot.get_guild(perceived.guild_id) if hasattr(bot, "get_guild") else None
    channel = guild.get_channel_or_thread(perceived.channel_id) if guild is not None else None
    if channel is None:
        return "no_channel"
    why = excluded(bot, settings, guild, channel, perceived)
    if why:
        return f"excluded_{why}"
    redis = getattr(bot, "redis", None)
    outcome = "no_fire"
    for hit in sorted(hits, key=lambda h: h.trigger.kind != "wake"):
        trigger = hit.trigger
        state = await triggers.blocked_by_state(
            redis, trigger, guild_id=perceived.guild_id, channel_id=perceived.channel_id,
            user_id=perceived.author_id, now=now)
        if state:
            outcome = state
            continue
        if not triggers.roll(trigger.chance, rng):
            outcome = "chance"
            continue
        if not await triggers.claim(redis, trigger, guild_id=perceived.guild_id,
                                    channel_id=perceived.channel_id,
                                    user_id=perceived.author_id, now=now):
            outcome = "cooldown"
            continue
        if trigger.kind == "wake":
            from services import shades_service
            from shades import wake
            signal = wake.WakeSignal(wake.KIND_TRIGGER,
                                     wake.STRONG if hit.address else wake.AMBIGUOUS,
                                     trigger.word, note=trigger.note,
                                     note_author=trigger.note_author)
            await shades_service.on_wake(bot, perceived, signal)
            return "woken"
        from shades import render
        sent = await render.send(channel, [triggers.pick_reply(trigger, rng)],
                                 me=getattr(guild, "me", None),
                                 reply_to=perceived.message_id if trigger.reply_to_message else None)
        return "replied" if sent.status == "sent" else f"reply_{sent.status}"
    return outcome


async def on_candidate(bot, perceived, *, now: Optional[float] = None,
                       rng: Callable[[], float] = random.random) -> str:
    """A message the shade's name did not wake, in a server with triggers."""
    outcome = "no_hit"
    try:
        settings = _settings(bot, perceived.guild_id)
        raw, _ = triggers.of_config(settings) if settings is not None else (None, False)
        hits = triggers.matcher_for(perceived.guild_id, raw).find(perceived.content) if raw else []
        if hits:
            outcome = await fire(bot, settings, perceived, hits, now=now, rng=rng)
    except Exception:  # noqa: BLE001 - a broken trigger costs the trigger only
        logger.exception("Shades trigger check failed in %s", perceived.channel_id)
        outcome = "error"
    logger.debug("shades trigger: %s", outcome)
    if outcome != "woken":
        from services import shades_service
        await shades_service.on_message(bot, perceived)
    return outcome


NICK_NOTE = ("{n} different members recently called you {word}. It is not one of your wake "
             "words. If it fits, you may add it with triggers.add_own (kind \"wake\") and say so "
             "in passing; otherwise ignore this.")


async def on_call(bot, perceived, signal) -> Any:
    """A mention / reply wake: count the nickname used, if any, then the normal turn."""
    from services import shades_service
    try:
        names = _shade_names(bot, perceived.guild_id)
        word = triggers.nickname_candidate(perceived.content, names)
        settings = _settings(bot, perceived.guild_id) if word else None
        if word and settings is not None:
            raw, _ = triggers.of_config(settings)
            known = {t.key for t in triggers.load_list(raw)}
            redis = getattr(bot, "redis", None)
            if word not in known:
                count = await triggers.count_nickname(redis, perceived.guild_id, word,
                                                      perceived.author_id)
                if (count >= triggers.NICK_MIN_MEMBERS and redis is not None
                        and await redis.set(f"shades:trig:nicknoted:{perceived.guild_id}:{word}",
                                            "1", ex=triggers.NICK_TTL_S, nx=True)):
                    import json
                    signal = dataclasses.replace(signal, note=NICK_NOTE.format(
                        n=count, word=json.dumps(word, ensure_ascii=False)), note_author="code")
    except Exception as exc:  # noqa: BLE001
        logger.debug("nickname counting failed: %s", exc)
    return await shades_service.on_wake(bot, perceived, signal)


# --------------------------------------------------------------------------- #
# Action handlers
# --------------------------------------------------------------------------- #

def _refused(code: str, **kw) -> ActionResult:
    return ActionResult.refused(code, **kw)


async def _stored(ctx: ActionContext) -> Tuple[Optional[Dict[str, Any]], Optional[ActionResult]]:
    manager = getattr(ctx.bot, "module_manager", None)
    if manager is None:
        return None, ActionResult.failed("trigger_unavailable")
    try:
        stored = await asyncio.wait_for(manager.get_module_config(ctx.guild.id, MODULE_ID),
                                        timeout=DB_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        return None, ActionResult.failed("trigger_unavailable")
    if not isinstance(stored, dict) or not stored:
        return None, ActionResult.failed("trigger_unavailable")
    return dict(stored), None


def commander_refusal(ctx: ActionContext, stored: Dict[str, Any]) -> Optional[ActionResult]:
    """The rights to configure the shade (``commanders``, PLAN §12)."""
    member = ctx.actor.member
    if member is None:
        return _refused("member_perms", permissions=["manage_guild"])
    if getattr(member, "id", None) == getattr(ctx.guild, "owner_id", None):
        return None
    perms = getattr(member, "guild_permissions", None)
    if not (getattr(perms, "manage_guild", False) or getattr(perms, "administrator", False)):
        return _refused("member_perms", permissions=["manage_guild"])
    commanders = stored.get("commanders") if isinstance(stored.get("commanders"), dict) else {}
    roles = {str(r) for r in (commanders.get("roles") or [])}
    if commanders.get("mode") == "roles" and roles:
        mine = {str(getattr(r, "id", r)) for r in (getattr(member, "roles", None) or ())}
        if not mine & roles:
            return _refused("trigger_commander_role")
    return None


def _member_names(guild) -> List[str]:
    names: List[str] = []
    for member in itertools.islice(getattr(guild, "members", None) or (), MEMBER_SCAN_MAX):
        names.extend(n for n in (getattr(member, "name", None), getattr(member, "global_name", None),
                                 getattr(member, "display_name", None), getattr(member, "nick", None))
                     if isinstance(n, str))
    return names


async def sample_texts(ctx: ActionContext) -> List[str]:
    """Recent messages of the server for the frequency test.

    Source: the Redis rings of every channel of the server (50 messages each,
    expiring), then — when they hold fewer than :data:`RING_ENOUGH` — the
    current channel's Discord history (up to :data:`HISTORY_LIMIT`). Bots and
    the request itself are left out.
    """
    from shades import perception

    bot_id = getattr(getattr(ctx.bot, "user", None), "id", None)
    by_id: Dict[int, str] = {}
    redis = getattr(ctx.bot, "redis", None)
    try:
        for channel_id in (await perception.ring_channels(redis, ctx.guild.id))[:25]:
            for msg in await perception.recent(redis, channel_id):
                if msg.author_id != bot_id:
                    by_id[msg.message_id] = msg.content
    except Exception as exc:  # noqa: BLE001
        logger.debug("trigger sample (rings) failed: %s", exc)
    history = getattr(ctx.channel, "history", None)
    if len(by_id) < RING_ENOUGH and history is not None:
        async def _read():
            async for msg in history(limit=HISTORY_LIMIT):
                if not getattr(msg.author, "bot", False):
                    by_id[msg.id] = msg.content or ""
        try:
            await asyncio.wait_for(_read(), timeout=HISTORY_TIMEOUT_S)
        except Exception as exc:  # noqa: BLE001 - a partial sample is still a sample
            logger.debug("trigger sample (history) failed: %s", exc)
    state = ctx.extras.get("shade_turn") if isinstance(ctx.extras, dict) else None
    request_id = getattr(state, "request_message_id", None)
    by_id.pop(request_id, None)
    return list(by_id.values())


async def _moderate(ctx: ActionContext, texts: List[str]) -> Optional[ActionResult]:
    """One output check for the word, replies and note (fails closed)."""
    from shades import safety

    text = "\n".join(t for t in texts if t)
    gateway = getattr(ctx.bot, "gateway", None)
    llm = getattr(gateway, "llm", None)
    try:
        if llm is not None and not gateway.llm_available():
            llm = None
    except Exception:  # noqa: BLE001
        llm = None
    try:
        verdict = await asyncio.wait_for(safety.check_output(
            llm, text, guild_id=ctx.guild.id, user_id=ctx.actor.id, correlation_id=ctx.turn_id),
            timeout=MODERATION_TIMEOUT_S)
    except Exception:  # noqa: BLE001
        return _refused("trigger_moderation_unavailable")
    if not verdict.allowed:
        return _refused("trigger_moderation_unavailable"
                        if verdict.reason == "moderation_unavailable" else "trigger_text_refused")
    if (verdict.text or "").strip() != text.strip():
        return _refused("trigger_text_refused")   # links / mentions / personal data inside
    # External guardrails (P2-16, PLAN §4.1 / §8.9): third-party text checked
    # once at registration; a failed configured detector refuses.
    from shades import guardrails
    code = await guardrails.refusal(ctx.bot, text, "third_party", guild_id=ctx.guild.id,
                                    user_id=ctx.actor.id)
    if code:
        return _refused("trigger_moderation_unavailable" if code == "unavailable"
                        else "trigger_text_refused")
    return None


async def _save(ctx: ActionContext, stored: Dict[str, Any], new: List[Dict[str, Any]],
                done: Dict[str, Any], data: Dict[str, Any]) -> ActionResult:
    before = stored.get("triggers") if isinstance(stored.get("triggers"), list) else []
    config = dict(stored)
    config["triggers"] = new
    config.pop("state", None)  # the Manage panel owns the state
    manager = ctx.bot.module_manager
    try:
        ok, error = await manager.save_module_config(
            ctx.guild.id, MODULE_ID, config, actor_id=ctx.requested_by or ctx.actor.id,
            locale=ctx.locale)
    except Exception:  # noqa: BLE001
        ok, error = False, None
    if not ok:
        return _refused("trigger_save_failed", error=error or "")
    result = ActionResult("ok", done=done, data=data)
    result.snapshot = {"kind": "shade_triggers", "before": list(before), "after": list(new)}
    return result


def _find(stored: Dict[str, Any], word: str) -> Tuple[List[Dict[str, Any]], Optional[int]]:
    raw = [dict(t) for t in (stored.get("triggers") or []) if isinstance(t, dict)]
    key = triggers.normalize_word(word)
    index = next((i for i, t in enumerate(raw) if triggers.normalize_word(t.get("word", "")) == key),
                 None)
    return raw, index


async def _check_chance(ctx, word: str, position: str, kind: str, chance: int):
    hits, sampled = triggers.frequency(await sample_texts(ctx), word, position)
    return triggers.judge_frequency(kind, chance, hits, sampled)


async def _create(ctx: ActionContext, params, *, own: bool) -> ActionResult:
    stored, refusal = await _stored(ctx)
    if refusal is not None:
        return refusal
    raw, on_own = triggers.of_config(stored)
    if not own:
        refusal = commander_refusal(ctx, stored)
        if refusal is not None:
            return refusal
    existing = triggers.load_list(raw)
    kind, word = params.kind, params.word.strip()
    replies = [r.strip() for r in params.replies] if kind == "reply" else []
    if own:
        if kind == "reply" and not on_own:
            return _refused("trigger_own_not_allowed")
        if kind == "wake" and await triggers.nickname_members(
                getattr(ctx.bot, "redis", None), ctx.guild.id, word) < triggers.NICK_MIN_MEMBERS:
            return _refused("trigger_own_not_allowed")
    code = (triggers.check_word(word, kind, names=_shade_names(ctx.bot, ctx.guild.id),
                                member_names=_member_names(ctx.guild))
            or (triggers.check_replies(replies) if kind == "reply" else None)
            or triggers.check_note(params.note) or triggers.check_caps(existing, kind))
    if code is None and any(t.key == triggers.normalize_word(word) for t in existing):
        code = "trigger_exists"
    if code is not None:
        return _refused(code, word=word)
    chance = params.chance if params.chance is not None else triggers.DEFAULT_CHANCE[kind]
    if own and kind == "reply":
        chance = min(chance, triggers.DEFAULT_CHANCE["reply"])
    verdict = await _check_chance(ctx, word, params.position, kind, chance)
    if verdict.refused:
        return _refused(verdict.refused, word=word)
    refusal = await _moderate(ctx, [word, *replies, params.note])
    if refusal is not None:
        return refusal
    cd_c, cd_m = triggers.DEFAULT_COOLDOWNS[kind]
    author = "shade" if own else str(ctx.requested_by or ctx.actor.id or "")
    trigger = triggers.Trigger(
        word=word, kind=kind, position=params.position, replies=replies, chance=verdict.chance,
        cooldown_channel_s=(params.cooldown_channel_min * 60
                            if params.cooldown_channel_min is not None else cd_c),
        cooldown_member_s=(params.cooldown_member_min * 60
                           if params.cooldown_member_min is not None else cd_m),
        reply_to_message=params.reply_to_message, note=params.note.strip(),
        note_author=author if params.note.strip() else "", added_by=author)
    new = [dict(t) for t in (raw or []) if isinstance(t, dict)] + [trigger.to_dict()]
    return await _save(ctx, stored, new, done={"word": word, "kind": kind, "chance": verdict.chance,
                                               "own": own},
                       data={"word": word, "kind": kind, "chance": verdict.chance,
                             "chance_lowered": verdict.lowered,
                             "note": "Tell them in one short sentence, in your voice."})


async def add(ctx, params):
    return await _create(ctx, params, own=False)


async def add_own(ctx, params):
    return await _create(ctx, params, own=True)


async def wake_add(ctx, params):
    return await _create(ctx, triggers.AddParams(word=params.word, kind="wake", note=params.note),
                         own=False)


async def update(ctx, params):
    stored, refusal = await _stored(ctx)
    if refusal is None:
        refusal = commander_refusal(ctx, stored)
    if refusal is not None:
        return refusal
    raw, index = _find(stored, params.word)
    if index is None:
        return _refused("trigger_not_found", word=params.word)
    entry = dict(raw[index])
    current = triggers.from_dict(entry)
    if current is None:
        return _refused("trigger_not_found", word=params.word)
    texts: List[str] = []
    if params.replies is not None and current.kind == "reply":
        replies = [r.strip() for r in params.replies]
        code = triggers.check_replies(replies)
        if code:
            return _refused(code, word=current.word)
        entry["replies"] = replies
        texts.extend(replies)
    if params.note is not None:
        code = triggers.check_note(params.note)
        if code:
            return _refused(code, word=current.word)
        entry["note"] = params.note.strip()
        entry["note_author"] = str(ctx.requested_by or ctx.actor.id or "")
        texts.append(params.note)
    for name, minutes in (("cooldown_channel_s", params.cooldown_channel_min),
                          ("cooldown_member_s", params.cooldown_member_min)):
        if minutes is not None:
            entry[name] = minutes * 60
    if params.reply_to_message is not None:
        entry["reply_to_message"] = params.reply_to_message
    chance, lowered = current.chance, False
    if params.chance is not None or params.position is not None:
        position = params.position or current.position
        wanted = params.chance if params.chance is not None else current.chance
        verdict = await _check_chance(ctx, current.word, position, current.kind, wanted)
        if verdict.refused:
            return _refused(verdict.refused, word=current.word)
        entry.update(position=position, chance=verdict.chance)
        chance, lowered = verdict.chance, verdict.lowered
    if texts:
        refusal = await _moderate(ctx, texts)
        if refusal is not None:
            return refusal
    raw[index] = entry
    return await _save(ctx, stored, raw, done={"word": current.word, "updated": True},
                       data={"word": current.word, "chance": chance, "chance_lowered": lowered})


async def _delete(ctx, params, *, wake_only: bool) -> ActionResult:
    stored, refusal = await _stored(ctx)
    if refusal is None:
        refusal = commander_refusal(ctx, stored)
    if refusal is not None:
        return refusal
    key = triggers.normalize_word(params.word)
    if key in {triggers.normalize_word(n) for n in _shade_names(ctx.bot, ctx.guild.id)}:
        # The name, the mention and a reply to the shade always work (PLAN §4.1).
        return _refused("trigger_name_fixed", word=params.word)
    raw, index = _find(stored, params.word)
    if index is None or (wake_only and raw[index].get("kind") != "wake"):
        return _refused("trigger_not_found", word=params.word)
    removed = raw.pop(index)
    return await _save(ctx, stored, raw, done={"word": removed.get("word"), "removed": True},
                       data={"word": removed.get("word"), "removed": True})


async def remove(ctx, params):
    return await _delete(ctx, params, wake_only=False)


async def wake_remove(ctx, params):
    return await _delete(ctx, params, wake_only=True)


async def restore(ctx, params):
    """The undo of a trigger change: the list goes back, unless it changed since."""
    from actions.undo import load_run, usable_snapshot

    row, refusal = await load_run(ctx, params.run_id, CHANGE_IDS)
    if refusal is not None:
        return refusal
    snap = usable_snapshot(row)
    if snap.get("kind") != "shade_triggers":
        return _refused("undo_unknown")
    stored, refusal = await _stored(ctx)
    if refusal is None:
        refusal = commander_refusal(ctx, stored)
    if refusal is not None:
        return refusal
    current = stored.get("triggers") if isinstance(stored.get("triggers"), list) else []
    if current != (snap.get("after") or []):
        return _refused("undo_changed_since")
    return await _save(ctx, stored, list(snap.get("before") or []), done={"restored": True},
                       data={"restored": True})
