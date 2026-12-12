"""Shades conversation entry points (PLAN §4.3, §4.4, §4.6, §5, §14.2).

``cogs/shades.py`` spawns:

- :func:`on_wake` for a message that calls the shade (P1-03 wake signal);
- :func:`on_message` for every other perceived message;
- :func:`on_reaction` for a reaction in a perceived channel.

Each message is attached to a conversation (P1-04). :func:`run_turn` then
takes the per-conversation turn lock, waits the short batching window,
gathers the messages that arrived meanwhile and runs, in this order:

1. ``safety.check_input`` (local: normalisation, injection score → read-only)
   and ``abuse.observe`` (flood; the same request again and again → silence);
2. the **gate** (``shades/gate.py``: called or not, tier 5 pause, cooldowns,
   small model for ambiguous calls) — no typing indicator yet;
3. the **full turn**: ``safety.check_request`` (refusal cache, moderation of
   the request: illegal → short in-voice refusal, ``severe``), typing indicator, bounded context
   (``shades/context.py``), layered prompt (``shades/prompt.py``), the brain
   (``shades/brain.py``: model, linter, ``safety.check_output``), then the
   render (``shades/render.py``) and the conversation bookkeeping;
4. ``abuse.record`` on the requester's own signals (attempt level, automatic
   block, alert), a short refusal instead of a blocked output;
5. the **turn record** in ``shade_turns`` (background, ``bot.spawn``) for
   every full turn: reply, silence, refused, blocked output or error.

Gate refusals are not turns: they are logged at debug and not stored.
"""

from __future__ import annotations

import asyncio
import hashlib
import contextvars
import dataclasses
import json
import logging
import os
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, List, Optional, Sequence

from shades import abuse, blocks, brain, confidentiality, gate, perception, render, safety
from shades import charter, debug_button, delegation, native_actions, provenance, retention
from shades import bare, suspicion, telemetry
from shades import errors as shade_errors
from shades import metrics as shade_metrics
from shades import context as context_mod
from shades import conversations as conv
from shades import prompt as prompt_mod
from shades.builtin import MODDY, BuiltinShade
from shades.context import ContextBundle, ContextChunk
from utils import background
from utils.bot_permissions import channel_missing

logger = logging.getLogger("moddy.shades.service")

Sleeper = Callable[[float], Awaitable[None]]


def shade_for(bot, guild_id: int) -> BuiltinShade:
    """The shade that speaks in ``guild_id`` (P2-09): its deployed custom shade, else Moddy.

    Memory only (``shades.custom.resolve.cached``): the listener refreshed the
    entry before spawning the turn (``cogs/shades.py``), so no SQL here. The
    evaluation harness replaces this function for a case's ``setup.sheet``.
    """
    from shades.custom import resolve

    entry = resolve.cached(guild_id)
    return entry.shade if entry is not None and entry.shade is not None else MODDY


def rules_for(bot, guild_id: int) -> tuple:
    """The server's stricter rules in force (P2-09), from memory."""
    from shades.custom import resolve

    return resolve.rules_for(guild_id)


def _bot_id(bot) -> Optional[int]:
    return getattr(getattr(bot, "user", None), "id", None)


async def on_wake(bot, perceived, signal, *, now: Optional[float] = None,
                  sleep: Sleeper = asyncio.sleep) -> Optional[dict]:
    """The shade was called by ``perceived`` (``signal``: ``shades.wake.WakeSignal``)."""
    attachment = await conv.attach(getattr(bot, "redis", None), perceived, signal,
                                   now=now, bot_user_id=_bot_id(bot),
                                   names=shade_for(bot, perceived.guild_id).wake_names())
    return await run_turn(bot, perceived, attachment, signal=signal, sleep=sleep)


async def on_message(bot, perceived, *, now: Optional[float] = None,
                     sleep: Sleeper = asyncio.sleep) -> Optional[dict]:
    """A perceived message that did not call the shade."""
    attachment = await conv.attach(getattr(bot, "redis", None), perceived, None,
                                   now=now, bot_user_id=_bot_id(bot),
                                   names=shade_for(bot, perceived.guild_id).wake_names())
    if attachment.addressed == "no":
        # Part of the conversation, not for the shade. If a turn is running it
        # joins the next one as context.
        if attachment.conversation_id is not None:
            await _note_pending(bot, perceived, attachment)
        if _initiatives_on(bot, perceived.guild_id):
            # P2-10: off by default; the module is imported only where they are on.
            from services import shades_initiative
            return await shades_initiative.consider(bot, perceived, attachment, now=now)
        return None
    if attachment.conversation_id is None:
        return None
    return await run_turn(bot, perceived, attachment, signal=None, sleep=sleep)


def _initiatives_on(bot, guild_id: int) -> bool:
    """``initiative.enabled`` in the cached config (P2-10). No import, no I/O."""
    try:
        from modules.shades import cached_settings
        cfg = cached_settings(bot, guild_id)
    except Exception:  # noqa: BLE001
        return False
    init = (getattr(cfg, "model_extra", None) or {}).get("initiative") if cfg else None
    return isinstance(init, dict) and init.get("enabled") is True


async def on_reaction(bot, *, channel_id: int, message_id: int, user_id: int) -> bool:
    return await conv.on_reaction(getattr(bot, "redis", None), channel_id=channel_id,
                                  message_id=message_id, user_id=user_id)


async def _note_pending(bot, perceived, attachment) -> None:
    redis = getattr(bot, "redis", None)
    if redis is None:
        return
    key = conv.turn_key(attachment, perceived.channel_id, perceived.author_id)
    try:
        if await redis.exists(conv.lock_key(key)):
            await conv.add_pending(redis, key, perceived.message_id)
    except Exception as exc:  # noqa: BLE001
        logger.debug("pending note failed: %s", exc)


async def run_turn(bot, perceived, attachment, *, signal=None,
                   sleep: Sleeper = asyncio.sleep) -> Optional[dict]:
    """One turn at a time per conversation; messages during a turn join the next.

    Returns the decision (logged at debug; used by tests), or None when another
    turn holds the lock (the message was added to its pending list and recorded
    as the conversation's ask). Once the lock is released, an ask that arrived
    after the batch window gets its own turn right away (:func:`_follow_up`).
    """
    decision = await _locked_turn(bot, perceived, attachment, signal=signal, sleep=sleep)
    if decision is not None:
        await _follow_up(bot, perceived, attachment, sleep=sleep)
    return decision


async def _follow_up(bot, perceived, attachment, *, sleep: Sleeper = asyncio.sleep) -> None:
    """Answer the message asked while this turn ran (lock released). Never raises."""
    redis = getattr(bot, "redis", None)
    if redis is None:
        return
    key = conv.turn_key(attachment, perceived.channel_id, perceived.author_id)
    try:
        ask = await conv.take_ask(redis, key)
    except Exception as exc:  # noqa: BLE001 - the sweep retries it
        logger.debug("take_ask failed for %s: %s", key, exc)
        return
    if ask is not None:
        dispatch_ask(bot, ask, sleep=sleep)


def _ask_payload(perceived, attachment, signal) -> dict:
    return {"perceived": perceived.to_json(), "attachment": dataclasses.asdict(attachment),
            "signal": dataclasses.asdict(signal) if signal is not None else None,
            "author_id": perceived.author_id}


def dispatch_ask(bot, ask: dict, *, sleep: Sleeper = asyncio.sleep) -> bool:
    """Start the turn answering ``ask`` (from :func:`conv.take_ask`). Never raises."""
    try:
        from shades.perception import PerceivedMessage
        from shades.wake import WakeSignal
        perceived = PerceivedMessage.from_json(ask["perceived"])
        attachment = conv.Attachment(**ask["attachment"])
        signal = WakeSignal(**ask["signal"]) if ask.get("signal") else None
    except Exception as exc:  # noqa: BLE001 - a malformed ask is dropped
        logger.debug("ask dropped: %s", exc)
        return False
    logger.info("Shades answering message %s asked during a turn", perceived.message_id)
    spawn = getattr(bot, "spawn", None) or background.spawn
    spawn(run_turn(bot, perceived, attachment, signal=signal, sleep=sleep))
    return True


async def sweep_asks(bot) -> int:
    """Asks left behind by a turn that died (restart, crash): answered now.
    Returns how many were started. Never raises."""
    redis = getattr(bot, "redis", None)
    if redis is None:
        return 0
    try:
        orphans = await conv.orphan_asks(redis)
    except Exception as exc:  # noqa: BLE001
        logger.debug("ask sweep failed: %s", exc)
        return 0
    return sum(1 for _, ask in orphans if dispatch_ask(bot, ask))


async def _locked_turn(bot, perceived, attachment, *, signal=None,
                       sleep: Sleeper = asyncio.sleep) -> Optional[dict]:
    redis = getattr(bot, "redis", None)
    key = conv.turn_key(attachment, perceived.channel_id, perceived.author_id)
    if redis is None:
        # No lock, no cooldowns, no conversation: the shade stays silent.
        decision = _decision(perceived, attachment, signal, [], busy=False)
        decision["outcome"] = "no_redis"
        logger.debug("shades turn (no redis): %s", decision)
        return decision
    async with conv.turn(redis, key) as held:
        if not held:
            try:
                await conv.add_pending(redis, key, perceived.message_id)
                await conv.add_ask(redis, key, _ask_payload(perceived, attachment, signal))
            except Exception as exc:  # noqa: BLE001
                logger.debug("add_pending failed: %s", exc)
            return None
        settings = conv.default_settings()
        if settings.batch_window_s > 0:
            _prewarm(bot, redis, perceived, signal)
            await sleep(settings.batch_window_s)  # answer once to back-to-back messages
        try:
            pending = await conv.take_pending(redis, key)
            if pending:
                # The requester's own messages are batched into this turn: their
                # ask is answered here. Someone else's still gets its own turn.
                await conv.drop_ask(redis, key, author_id=perceived.author_id)
        except Exception:  # noqa: BLE001
            pending = []
        if perceived.has_voice:
            # P2-21: a voice message replying to the shade / in its conversation
            # is transcribed on demand (labelled data), else marked "not heard".
            from shades import voice
            perceived = await voice.hear(bot, perceived, attachment, signal)
        busy = await conv.busy_state(redis, perceived.channel_id)
        decision = _decision(perceived, attachment, signal, pending, busy=busy.busy)
        # One trace per turn (P1-09): its id is the turn's correlation id, the
        # one every LLM call and every action run of this turn carries.
        decision["trace_id"] = uuid.uuid4().hex
        # Temporary team Debug button (shades/debug_button.py): bound to the turn.
        debug_token = debug_button.bind(decision["trace_id"])
        tel = telemetry.get()
        content = tel.enabled and await _content_allowed(bot, tel, perceived)
        try:
            with tel.span(
                    "workflow", "turn", trace_id=decision["trace_id"], content=content,
                    guild_id=perceived.guild_id, shade=shade_for(bot, perceived.guild_id).id,
                    wake=decision.get("wake"), addressed=attachment.addressed,
                    busy=busy.busy, pending=len(pending)) as root:
                await _turn(bot, redis, perceived, attachment, pending, busy, decision)
                root.set(outcome=decision.get("outcome"), tier=decision.get("tier"))
        except Exception as exc:  # noqa: BLE001 - one broken turn costs that turn only
            logger.exception("Shades turn failed in channel %s", perceived.channel_id)
            decision["outcome"] = "crashed"
            shade_errors.report(bot, "crash", perceived.guild_id,
                                channel_id=perceived.channel_id, error=type(exc).__name__,
                                trace=decision.get("trace_id"))
        finally:
            trace = debug_button.current() if debug_token is not None else None
            debug_button.unbind(debug_token)
        if trace is not None:
            await _debug_finish(bot, redis, perceived, decision, trace,
                                card=debug_button.called(signal, attachment))
        logger.debug("shades turn: %s", decision)
        return decision


def _prewarm(bot, redis, perceived, signal) -> None:
    """Start, during the batch window, the round trips the turn will make on the
    requester's message alone: request moderation, and (when the shade was
    clearly called) the skills embedding. Same calls, same answers — the turn
    finds them ready. A message batched in changes the request text: the turn
    then simply makes its own calls. Never raises."""
    try:
        text = perceived.content or ""
        if not text.strip():
            return
        spawn = getattr(bot, "spawn", None) or background.spawn
        llm = _llm(bot)
        if llm is not None:
            spawn(safety.prewarm_request(llm, text, guild_id=perceived.guild_id,
                                         user_id=perceived.author_id))
        if signal is not None and getattr(signal, "strength", None) == "strong":
            from shades import skills as skills_mod
            guild, channel = _channel(bot, perceived)
            if guild is not None and channel is not None:
                spawn(skills_mod.prewarm(bot, redis, guild, channel, text))
    except Exception as exc:  # noqa: BLE001
        logger.debug("shades prewarm skipped: %s", exc)


async def _debug_finish(bot, redis, perceived, decision: dict, trace, *, card: bool) -> None:
    """Store the turn's decision for the Debug button; the "no answer" card when
    the shade was called and nothing reached the channel. Never raises."""
    try:
        snapshot = dict(decision)
        snapshot["duration_ms"] = int((time.time() - trace.started) * 1000)
        snapshot["sent"] = sorted(set(decision.get("sent") or []) | set(trace.sent))
        snapshot["author_name"] = getattr(perceived, "author_name", None)
        snapshot["excerpt"] = (perceived.content or "")[:debug_button.EXCERPT]
        await debug_button.save(redis, trace.id, snapshot)
        if card and debug_button.wants_card(decision, trace):
            from utils.shades_debug_views import post_no_answer

            _guild, channel = _channel(bot, perceived)
            decision["debug_card"] = await post_no_answer(
                bot, channel, debug_id=trace.id, outcome=str(decision.get("outcome")),
                reply_to=perceived.message_id, name=shade_for(bot, perceived.guild_id).name,
                locale=trace.locale if trace.locale != "en-US" else None)
    except Exception as exc:  # noqa: BLE001 - debug only
        logger.debug("shades debug finish failed: %s", exc)


# --------------------------------------------------------------------------- #
# The turn
# --------------------------------------------------------------------------- #

#: Shade language → i18n locale of the voice phrases.
VOICE_LOCALES = {"fr": "fr", "en": "en-US", "es": "es-ES", "pt": "pt-BR", "de": "de"}
ERROR_NOTE_TTL_S = 3600


def _llm(bot):
    gateway = getattr(bot, "gateway", None)
    llm = getattr(gateway, "llm", None)
    if llm is None:
        return None
    try:
        return llm if gateway.llm_available() else None
    except Exception:  # noqa: BLE001
        return None


async def _tier(llm, guild_id: int) -> Optional[int]:
    if llm is None:
        return None
    try:
        return (await llm.tier_state(guild_id)).tier
    except Exception as exc:  # noqa: BLE001
        logger.debug("tier_state failed: %s", exc)
        return 3


async def _own_key_paused(llm, guild_id: int) -> bool:
    check = getattr(llm, "guild_key_paused", None)
    if check is None:
        return False
    try:
        return bool(await check(guild_id))
    except Exception:  # noqa: BLE001
        return False


def is_observed(guild_id: int) -> bool:
    """Observation mode (``SHADES_OBSERVE_GUILD_IDS``): the shade never speaks there."""
    import config

    return guild_id in (getattr(config, "SHADES_OBSERVE_GUILD_IDS", None) or ())


async def _premium(llm, guild_id: int) -> Optional[bool]:
    resolver = getattr(llm, "_premium_resolver", None)
    if resolver is None:
        return None
    try:
        return bool(await resolver(guild_id))
    except Exception:  # noqa: BLE001 - a tag is never worth a failure
        return None


async def _annotate_trace(bot, tel, llm, perceived, result, built, outcome, request_text,
                          sent_ids, participants=()) -> None:
    """Tags of the turn's root span (metadata), content only where allowed.

    Content was allowed when the turn opened (test server, requester not
    opted out); it is withdrawn if anyone whose words reached the prompt opted
    out since (their old messages may still be in the ring, P1-07).
    """
    from shades import privacy
    totals = result.totals()
    root = tel.current()
    root.set(outcome=outcome, model=totals["model"], provider=totals["provider"],
             tier=totals["tier"], catalog_version=totals["catalog_version"],
             prompt_version=built.version, charter_version=built.charter_version,
             sheet_version=getattr(built, "sheet_version", "") or None,
             cost_micros=totals["cost_micros"], tokens_in=totals["tokens_in"],
             tokens_out=totals["tokens_out"], premium=await _premium(llm, perceived.guild_id))
    if getattr(root, "content_ok", False):
        for user_id in list(participants)[:50]:
            try:
                opted_out = await privacy.is_opted_out(user_id, perceived.guild_id, bot=bot)
            except Exception:  # noqa: BLE001 - unsure = no content
                opted_out = True
            if opted_out:
                for span in root.walk():
                    span.content_ok, span.input, span.output = False, None, None
                break
    # Dropped by the span unless content is (still) allowed for this turn.
    root.content(input=request_text, output=result.text if sent_ids else "")


async def _content_allowed(bot, tel, perceived) -> bool:
    """Content may leave only for a test server, never for a member who opted out."""
    from shades import privacy

    if perceived.guild_id not in tel.content_guild_ids:
        return False
    try:
        opted_out = await privacy.is_opted_out(perceived.author_id, perceived.guild_id, bot=bot)
    except Exception:  # noqa: BLE001 - unsure = no content
        opted_out = True
    return tel.content_allowed(perceived.guild_id, opted_out=opted_out)


def _simulation(bot, guild_id: int) -> bool:
    try:
        from modules.shades import cached_settings

        settings = cached_settings(bot, guild_id)
        return getattr(settings, "state", "") == "simulation"
    except Exception:  # noqa: BLE001
        return False


def _channel(bot, perceived):
    guild = bot.get_guild(perceived.guild_id) if hasattr(bot, "get_guild") else None
    if guild is None:
        return None, None
    getter = getattr(guild, "get_channel_or_thread", None) or guild.get_channel
    return guild, getter(perceived.channel_id)


async def _detect_language(bot, text: str, ignore=()) -> Optional[str]:
    """Light local detection, sharing the translate button's model (no 2nd copy).

    The translate button's verdict is strict (it must never mislabel), so a
    short chat message ("Moddy ça vaaa ?") gets none. Picking the language of a
    *reply* is more forgiving: then the message's short chat words, then a
    lenient ranking among the languages shades speak (names removed).
    """
    from tools import langdetect

    service = getattr(bot, "translate_button", None)
    if not text.strip():
        return None
    if service is not None:
        try:
            detection = await service.detect(text)
        except Exception as exc:  # noqa: BLE001
            logger.debug("language detection failed: %s", exc)
            detection = None
        if getattr(detection, "language", None) in prompt_mod.SPOKEN:
            return detection.language
    words = langdetect.chat_words_language(text, prompt_mod.SPOKEN)
    if words:
        return words
    detector = getattr(service, "detector", None)
    if detector is None or not getattr(detector, "loaded", False):
        return None
    try:
        lenient = detector.best_among(text, prompt_mod.SPOKEN, ignore=ignore)
    except Exception as exc:  # noqa: BLE001
        logger.debug("lenient language detection failed: %s", exc)
        return None
    return getattr(lenient, "language", None)


async def _language(bot, guild, texts, policy=None, *, channel_texts=(), ignore=()) -> str:
    """The reply's language: the requester's words, else the channel's recent
    messages, else the shade's preferred language / the server's."""
    from utils.guild_language import guild_locale

    detected = await _detect_language(bot, " ".join(t for t in texts if t)[-1000:], ignore)
    if detected is None and channel_texts:
        detected = await _detect_language(
            bot, " ".join(t for t in channel_texts if t)[-1000:], ignore)
    try:
        fallback = await guild_locale(bot, guild)
    except Exception:  # noqa: BLE001
        fallback = None
    language = prompt_mod.pick_language(
        detected, fallback, preferred=getattr(policy, "preferred_language", None),
        follow=getattr(policy, "follow_language", True))
    debug_button.set_locale(VOICE_LOCALES.get(language))   # the Debug button's label
    return language


def _voice(key: str, language: str) -> str:
    from utils.i18n import t

    return t(f"shades.voice.{key}", locale=VOICE_LOCALES.get(language, "en-US"))


#: The requester of the running turn, resolved once (cache, then one REST
#: call). Without the startup member chunk ``guild.get_member`` misses anyone
#: who has not joined since the bot started: the Guard would then see no
#: permission at all and turn the owner's own order into an approval request.
_TURN_REQUESTER: contextvars.ContextVar = contextvars.ContextVar(
    "shades_turn_requester", default=None)


async def _resolve_requester(bot, perceived) -> None:
    """Bind the requester's Member for this turn's context. Never raises."""
    try:
        from utils.members import get_or_fetch_member
        guild = bot.get_guild(perceived.guild_id)
        member = await get_or_fetch_member(guild, perceived.author_id)
    except Exception as exc:  # noqa: BLE001 - a missing member only means fewer rights
        logger.debug("Shades requester lookup failed: %s", exc)
        member = None
    _TURN_REQUESTER.set((perceived.guild_id, perceived.author_id, member))


def _member(guild, user_id):
    """``guild.get_member`` that also knows the turn's resolved requester."""
    bound = _TURN_REQUESTER.get()
    if bound is not None and guild is not None and bound[2] is not None \
            and bound[0] == getattr(guild, "id", None) and bound[1] == user_id:
        return bound[2]
    get_member = getattr(guild, "get_member", None) if guild is not None else None
    return get_member(user_id) if callable(get_member) else None


async def _turn(bot, redis, perceived, attachment, pending, busy, decision: dict) -> None:
    await _resolve_requester(bot, perceived)
    # 0. The watcher's per-server breaker / channel pause, the guardrails' pause
    #    for a member whose conversation was stopped (P2-16): silence, no cost.
    from shades import guardrails, watch
    if await watch.tripped(redis, perceived.guild_id) or await watch.channel_paused(
            redis, perceived.channel_id):
        decision["outcome"] = "breaker"
        return
    if await guardrails.is_paused(redis, perceived.guild_id, perceived.author_id):
        decision["outcome"] = "guard_paused"
        return
    # 1. Local input checks: no model, no cost (normalisation, injection score).
    checked = await safety.check_input(bot, perceived)
    decision["input"] = {k: checked.details.get(k) for k in ("injection", "read_only", "flags")}
    if not checked.allowed:
        decision["outcome"] = "blocked_input"
        return
    # 2. Flood / the same request again and again (loop, automation) → silence.
    observed = await abuse.observe(redis, guild_id=perceived.guild_id,
                                   user_id=perceived.author_id, text=checked.text or "")
    if observed.repeated:
        decision["outcome"] = "loop"
        shade_errors.report(bot, "loop", perceived.guild_id, channel_id=perceived.channel_id,
                            user_id=perceived.author_id)
        await abuse.record(bot, guild_id=perceived.guild_id, user_id=perceived.author_id,
                           signals=observed, excerpt=checked.text or "")
        return
    llm = _llm(bot)
    if llm is not None and await _own_key_paused(llm, perceived.guild_id):
        # P2-18: the server's key failed and it chose "pause": silence until a new key.
        decision["outcome"] = "own_key_paused"
        return
    tier = await _tier(llm, perceived.guild_id)
    free_tier = tier
    if tier is not None and tier > 1 and _credits_on():
        # P2-19: credits the server bought may lift its degraded free tier
        # (a hint for the gate; the turn reserves below or stays free).
        from shades import credits
        tier = await credits.paid_tier(redis, perceived.guild_id, tier) or tier
    ring = await perception.recent(redis, perceived.channel_id)
    bot_id = _bot_id(bot)
    with telemetry.get().span("task", "gate", tier=tier) as span:
        verdict = await gate.decide(llm=llm, redis=redis, perceived=perceived,
                                    attachment=attachment, ring=ring, tier=tier,
                                    name=shade_for(bot, perceived.guild_id).name, bot_user_id=bot_id,
                                    correlation_id=decision.get("trace_id"))
        span.set(speak=verdict.speak, reason=verdict.reason, level=verdict.level,
                 used_llm=verdict.used_llm)
    decision["gate"] = verdict.verdict()
    decision["tier"] = tier
    shade_metrics.gate(bot, perceived.guild_id, verdict)
    if is_observed(perceived.guild_id):
        # Observation mode (P1-09 §5.7): everything up to the gate runs, the
        # shade never speaks. Only the decision is kept, never the content.
        would = ("notice" if verdict.notice is not None
                 else "speak" if verdict.speak else "silent")
        decision["outcome"] = f"observed_{would}"
        shade_metrics.observed(bot, perceived.guild_id, would)
        logger.info("shades observe guild=%s channel=%s conv=%s addressed=%s reason=%s "
                    "gate=%s would=%s", perceived.guild_id, perceived.channel_id,
                    attachment.conversation_id, attachment.addressed, attachment.reason,
                    verdict.reason, would)
        return
    if verdict.notice is not None:
        decision["outcome"] = f"notice_{verdict.notice}"
        await _send_notice(bot, perceived, verdict.notice)
        return
    if not verdict.speak:
        decision["outcome"] = f"gate_{verdict.reason}"
        return
    # 3. Server quotas (P2-17, §5.4): one exchange reserved atomically, given back
    #    when the turn does not answer. Only where the module is configured.
    quota = await _reserve_quota(bot, redis, perceived)
    if quota is not None:
        decision["quota"] = quota.record()
    paid, meter_token = None, None
    try:
        if tier != free_tier:
            # P2-19: free first, then credits — reserve the turn's worst case.
            from shades import credits
            from gateway.clients.llm import CREDIT_METER
            paid = await credits.reserve_turn(bot, redis, llm, perceived.guild_id, free_tier,
                                              turn_id=decision.get("trace_id"))
            if paid is None:
                tier = free_tier   # back to the free behaviour, never a hard stop
                if free_tier is not None and free_tier >= 5:
                    decision["outcome"] = "gate_pause"
                    return
            else:
                tier = paid.tier
                decision["credits"] = paid.record()
                meter_token = CREDIT_METER.set(paid.meter)
        await _full_turn(bot, redis, llm, perceived, attachment, pending, busy, ring, tier,
                         verdict, decision, checked, observed, quota=quota)
    finally:
        if meter_token is not None:
            from gateway.clients.llm import CREDIT_METER
            CREDIT_METER.reset(meter_token)
        if paid is not None:
            from shades import credits
            decision["credits"]["charged"] = await credits.settle(bot, redis, paid)
        if quota is not None:
            from shades import quotas
            await quotas.settle(redis, quota, decision.get("outcome"))


def _credits_on() -> bool:
    """P2-19 switch, read without importing ``shades/credits.py`` (RAM)."""
    import os

    return os.environ.get("SHADES_CREDITS_ENABLED", "").strip().lower() in (
        "1", "true", "yes", "on")


async def _reserve_quota(bot, redis, perceived):
    """The turn's quota (``shades/quotas.py``, imported only for Shades servers)."""
    try:
        from modules.shades import cached_settings
        cfg = cached_settings(bot, perceived.guild_id)
    except Exception:  # noqa: BLE001
        return None
    if cfg is None:
        return None
    from shades import quotas
    try:
        guild = bot.get_guild(perceived.guild_id)
        member = _member(guild, perceived.author_id)
        return await quotas.reserve_turn(redis, quotas.from_config(cfg), guild, member,
                                         perceived.author_id,
                                         commanders=quotas.commanders_of(cfg))
    except Exception as exc:  # noqa: BLE001 - a quota bug costs the quota, not the turn
        logger.debug("quota reservation failed: %s", exc)
        return None


async def _send_notice(bot, perceived, kind: str) -> None:
    guild, channel = _channel(bot, perceived)
    if channel is None:
        return
    language = await _language(bot, guild, [perceived.content])
    await render.send(channel, [_voice(kind, language)], me=getattr(guild, "me", None),
                      reply_to=perceived.message_id)


def _current_chunks(perceived, pending, ring) -> List[ContextChunk]:
    """The requester's message plus their messages batched into this turn."""
    by_id = {m.message_id: m for m in ring}
    msgs = [by_id[i] for i in pending if i in by_id and by_id[i].author_id == perceived.author_id
            and i != perceived.message_id]
    msgs.append(perceived)
    msgs.sort(key=lambda m: m.message_id)
    return [ContextChunk("requester", m.author_id, m.channel_id, m.message_id, m.content,
                         False, m.created_at / 1000) for m in msgs]


def _signals(checked, observed, *, input_illegal=False, request=None,
             output=None) -> "abuse.Signals":
    """Abuse signals of the requester's **own** turn only (PLAN §8.7 a)."""
    output = output or {}
    reason = output.get("reason")
    return abuse.Signals(
        injection=float(checked.details.get("injection") or 0.0),
        injection_hits=list(checked.details.get("injection_hits") or []),
        input_illegal=input_illegal,
        input_flagged=bool(request is not None and request.details.get("flagged")),
        output_blocked=reason in ("blocklist", "moderation", "impersonation"),
        output_severe=output.get("level") == "severe",
        flood=observed.flood)


async def _apply_abuse(bot, perceived, signals, turn_id, excerpt, verdicts) -> "abuse.Outcome":
    outcome = await abuse.record(bot, guild_id=perceived.guild_id, user_id=perceived.author_id,
                                 signals=signals, turn_id=turn_id, excerpt=excerpt)
    if outcome.level:
        verdicts["attempt"] = {"level": outcome.level, "blocked_s": outcome.blocked_s,
                               "escalate": outcome.escalate, "alerted": outcome.alerted,
                               **({"coordinated": True} if outcome.coordinated else {})}
    return outcome


async def _refuse(bot, channel, me, perceived, language, blocked_now: bool) -> List[int]:
    """One short in-voice refusal; "I'm not answering you for a while" when just blocked."""
    key = "refuse"
    if blocked_now and await blocks.notice_due(bot, perceived.guild_id, perceived.author_id):
        key = "blocked"
    sent = await render.send(channel, [_voice(key, language)], me=me,
                             reply_to=perceived.message_id)
    return sent.sent_ids


async def _full_turn(bot, redis, llm, perceived, attachment, pending, busy, ring, tier,
                     verdict, decision: dict, checked=None, observed=None,
                     initiative=None, quota=None) -> None:
    """:func:`_full_turn_body`, with the Debug button bound when no call bound it
    (initiatives, wake-ups, event subscriptions: no "no answer" card there)."""
    decision.setdefault("trace_id", uuid.uuid4().hex)
    token = debug_button.bind(decision["trace_id"])
    trace = debug_button.current() if token is not None else None
    try:
        await _full_turn_body(bot, redis, llm, perceived, attachment, pending, busy, ring,
                              tier, verdict, decision, checked, observed,
                              initiative=initiative, quota=quota)
    finally:
        debug_button.unbind(token)
        if trace is not None:
            await _debug_finish(bot, redis, perceived, decision, trace, card=False)


async def _full_turn_body(bot, redis, llm, perceived, attachment, pending, busy, ring, tier,
                          verdict, decision: dict, checked=None, observed=None,
                          initiative=None, quota=None) -> None:
    """One full turn. ``initiative`` (``shades.initiative.Evaluation``, P2-10): nobody
    asked — no requester, no write action but blocking, the current channel's
    context only (no memory), no refusal / error phrase, no DM."""
    checked = checked or safety.SafetyVerdict(True, text=perceived.content)
    observed = observed or abuse.Signals()
    guild, channel = _channel(bot, perceived)
    me = getattr(guild, "me", None)
    if channel is None or channel_missing(channel, me, ["send_messages"]):
        decision["outcome"] = "cannot_speak"  # silence, nothing spent (rule 13)
        return
    bot_id = _bot_id(bot)
    shade = shade_for(bot, perceived.guild_id)
    turn_id = decision.get("trace_id") or uuid.uuid4().hex
    tel = telemetry.get()
    current = _current_chunks(perceived, pending, ring)
    request_text = " ".join(c.text for c in current)
    conversation = None
    if attachment.conversation_id:
        conversation = await conv.get(redis, perceived.channel_id, attachment.conversation_id)
    chapter, turn_index = (conversation.chapter, conversation.turn_count) if conversation else (0, 0)

    # Request check: refusal cache, then moderation (illegal → refusal, severe).
    with tel.span("task", "moderation") as span:
        request = await safety.check_request(llm, redis, request_text,
                                             guild_id=perceived.guild_id,
                                             user_id=perceived.author_id, correlation_id=turn_id)
        span.set(allowed=request.allowed, reason=request.reason)
    if not request.allowed and initiative is not None:
        decision.update(outcome="initiative_refused", turn_id=turn_id, sent=[], text="")
        return
    if not request.allowed:
        own_words = [c.text for c in current]
        language = await _language(bot, guild, own_words)
        verdicts = {"gate": verdict.verdict(), "language": language,
                    "request": {"reason": request.reason, **request.details}}
        outcome = await _apply_abuse(
            bot, perceived, _signals(checked, observed,
                                     input_illegal=request.reason == "illegal_request"),
            turn_id, request_text, verdicts)
        sent_ids = await _refuse(bot, channel, me, perceived, language,
                                 bool(outcome.blocked_s))
        decision.update(outcome="refused", turn_id=turn_id, sent=sent_ids, text="")
        shade_metrics.turn(bot, perceived.guild_id, "refused", verdicts)
        spawn = getattr(bot, "spawn", None) or background.spawn
        spawn(_record_turn(bot, perceived=perceived, conversation_id=attachment.conversation_id,
                           chapter=chapter, turn_index=turn_index, outcome="refused",
                           result=brain.TurnResult(outcome="refused"), prompt=None,
                           verdicts=verdicts, sent_ids=sent_ids,
                           participants=sorted(participants_of(conversation, perceived)),
                           trace_id=turn_id),
              name=f"shades-turn-{turn_id}")
        return

    if quota is not None and not quota.allowed:
        # Limit reached (P2-17): one in-voice sentence, then silence — except a
        # distress, a report or a privacy request, which always get a turn.
        from shades import quotas
        if not quotas.is_exception(request_text, distress=bool(request.details.get("distress"))):
            sent_ids: List[int] = []
            if await quotas.notice_due(redis, quota):
                language = await _language(bot, guild, [c.text for c in current])
                sent = await render.send(channel, [_voice(quotas.voice_key(quota), language)],
                                         me=me, reply_to=perceived.message_id)
                sent_ids = sent.sent_ids
                from shades import watch
                await watch.signal(bot, "cost", guild_id=perceived.guild_id,
                                   user_id=perceived.author_id, channel_id=perceived.channel_id,
                                   detail=quota.full or "")
            decision.update(outcome="quota_notice" if sent_ids else "quota", turn_id=turn_id,
                            sent=sent_ids, text="")
            return
        decision.setdefault("quota", {})["exception"] = True

    # External guardrails on the request (P2-16, PLAN §8.9): observation mode
    # records only; a failed configured detector restricts the turn.
    from shades import guardrails
    guard_in = guardrails.NONE
    if initiative is None:
        guard_in = await guardrails.on_input(bot, request_text, guild_id=perceived.guild_id,
                                             user_id=perceived.author_id,
                                             correlation_id=turn_id)
    guard_record = {"input": guard_in.record()} if guard_in.verdict else {}
    if guard_in.applied and guard_in.effect == "stop":
        language = await _language(bot, guild, [c.text for c in current])
        verdicts = {"gate": verdict.verdict(), "language": language, "guard": guard_record}
        signals = _signals(checked, observed, request=request)
        signals.guard_manipulation = True   # likely / repeated detection: serious (§8.9)
        outcome = await _apply_abuse(bot, perceived, signals, turn_id, request_text, verdicts)
        sent_ids = []
        if not outcome.blocked_s:
            sent = await render.send(channel, [_voice("stop", language)], me=me,
                                     reply_to=perceived.message_id)
            sent_ids = sent.sent_ids
        else:
            sent_ids = await _refuse(bot, channel, me, perceived, language, True)
        decision.update(outcome="guard_stopped", turn_id=turn_id, sent=sent_ids, text="")
        shade_metrics.turn(bot, perceived.guild_id, "guard_stopped", verdicts)
        _watch(bot, perceived, verdicts)
        spawn = getattr(bot, "spawn", None) or background.spawn
        spawn(_record_turn(bot, perceived=perceived, conversation_id=attachment.conversation_id,
                           chapter=chapter, turn_index=turn_index, outcome="guard_stopped",
                           result=brain.TurnResult(outcome="refused"), prompt=None,
                           verdicts=verdicts, sent_ids=sent_ids,
                           participants=sorted(participants_of(conversation, perceived)),
                           trace_id=turn_id),
              name=f"shades-turn-{turn_id}")
        return

    attempt_box: dict = {}

    async def _attempt_once(output=None, blocked=False) -> "abuse.Outcome":
        """Classify the requester's own turn once (``shades.block_user`` may ask early)."""
        if initiative is not None:  # nobody asked: there is no requester's turn to classify
            return abuse.Outcome(level=None)
        if "outcome" not in attempt_box:
            signals = _signals(checked, observed, request=request, output=output)
            signals.guard_manipulation = tooling_state.guard_manipulation
            attempt_box["outcome"] = await _apply_abuse(bot, perceived, signals, turn_id,
                                                        request_text, attempt_box.setdefault(
                                                            "verdicts", {}))
        return attempt_box["outcome"]

    tooling_state = native_actions.TurnState()
    tooling_state.restricted = guard_in.restricted
    tooling_state.report_signals = {
        k: v for k, v in (("flagged", bool(request.details.get("flagged"))),
                          ("distress", bool(request.details.get("distress"))),
                          ("guard_attack", (guard_in.verdict or {}).get("attack")))
        if v}
    typing = render.TypingIndicator(channel)
    if not shade_errors.config_failure_active():
        # The provider refused access a moment ago: this call fails too, so no
        # "is typing…" that ends in nothing.
        typing.start()
    try:
        context_span = tel.span("task", "context", busy=busy.busy)
        with context_span as span:
            budget = context_mod.budget_for(tier or 3, busy=busy.busy)
            bundle = context_mod.build_context(conversation, ring, budget,
                                               requester_id=perceived.author_id, busy=busy.busy)
            own_words = [c.text for c in current]
            if conversation is not None:
                own_words = [e.text for e in conversation.transcript
                             if e.author_id == perceived.author_id][-3:] + own_words
            channel_words = [m.content for m in ring[-10:]
                             if m.author_id != bot_id and (m.content or "").strip()]
            language = await _language(bot, guild, own_words, shade.policy,
                                       channel_texts=channel_words,
                                       ignore=(shade.name, "moddy"))
            long_request = prompt_mod.is_long_request(request_text)
            names = {m.author_id: m.author_name for m in ring}
            names[perceived.author_id] = perceived.author_name
            # Confidentiality (PLAN §8.8): what this channel's readers could not see
            # where it was said never reaches the prompt.
            full_chunks = list(bundle.chunks)
            conf = _filter_context(bot, guild, channel, perceived, full_chunks)
            bundle.chunks = conf.kept
            if conf.withheld:
                decision["withheld"] = dict(conf.reasons)
            tooling_state.names = dict(names)
            # Memory (PLAN §9, P2-06): the requester's notes and this server's /
            # channel's, scopes recomputed now, through the same confidentiality
            # filter (withheld notes never ask for a private answer).
            memory_chunks = [] if initiative is not None else await _recall_memory(
                bot, guild, channel, perceived, request_text, budget.memory_tokens)
            if memory_chunks:
                bundle.chunks = memory_chunks + bundle.chunks
                bundle.tokens["memory"] = sum(context_mod.chunk_tokens(c.text)
                                              for c in memory_chunks)
            # An injection only costs its author (shades/suspicion.py): another
            # member's flagged message is left out, this turn keeps its tools;
            # a flagged requester stays read-only for a while, and knows why.
            bundle.chunks, flagged = safety.split_context_injection(bundle.chunks)
            context_injection = {"score": max((f["score"] for f in flagged), default=0.0),
                                 "dropped": len(flagged)}
            requester = None if initiative is not None else perceived.author_id
            for item in flagged:
                author = item["chunk"].author_id
                if author and author != requester:
                    await _suspect(bot, guild, channel, author, item["chunk"].message_id,
                                   item["score"], item["hits"])
            if requester and checked.read_only:
                await _suspect(bot, guild, channel, requester, perceived.message_id,
                               float(checked.details.get("injection") or 1.0),
                               checked.details.get("injection_hits") or ())
            suspected = await suspicion.get(redis, guild.id, requester)
            read_only = checked.read_only or suspected is not None
            if suspected is not None:
                decision["suspected_until"] = suspected.get("until")
            # A guardrail detection (active) or a failed detector: no action.
            if guard_in.restricted or (guard_in.applied and guard_in.effect == "mark"):
                read_only = True
            notes = []
            if suspected is not None:
                notes.append(suspicion.requester_note(suspected))
            if flagged:
                notes.append(suspicion.DROPPED_NOTE)
            if request.details.get("distress"):
                notes.append(safety.DISTRESS_NOTE)
                from shades.triggers import mark_serious   # P2-11: no canned replies now
                await mark_serious(redis, perceived.channel_id)
            if decision.get("trigger_note"):   # P2-11: data, never an instruction
                from shades import triggers as triggers_mod
                notes.append(triggers_mod.note_line(*decision["trigger_note"]))
            if getattr(guild, "emojis", None):   # P2-14: the server's most used emojis
                from shades import server_emojis
                emoji_line = await server_emojis.note_for(bot, redis, guild, shade.policy)
                if emoji_line:
                    notes.append(emoji_line)
            if await abuse.is_weary(redis, perceived.guild_id, perceived.author_id):
                notes.append(abuse.WEARY_NOTE)
            if conf.withheld and initiative is None:
                notes.append(prompt_mod.PRIVATE_NOTE)
            if initiative is not None:
                from shades import initiative as initiative_mod
                # A scheduled wake-up (P2-12) carries its own code note.
                notes.append(getattr(initiative, "note", None)
                             or initiative_mod.note_for(initiative))
            # Skills (P2-15): the server's index, "probably useful" and, for a
            # critical situation, the common skill itself (never raises).
            from shades import skills as skills_mod
            turn_skills = await skills_mod.for_turn(
                bot, redis, guild, channel, request_text,
                distress=bool(request.details.get("distress")), correlation_id=turn_id)
            notes.extend(turn_skills.notes)
            if turn_skills.suggested or turn_skills.injected_name:
                decision["skills"] = {"suggested": turn_skills.suggested,
                                      "injected": turn_skills.injected_name}
            # Personality (P2-08): light mood (Redis, simple signals) and relation.
            mood_line, relation_line = await _mood_and_relation(
                bot, redis, shade, guild, perceived, request_text, memory_chunks,
                busy=busy.busy, hostile=bool(checked.details.get("injection")
                                             or request.details.get("flagged")))
            prompt_input = prompt_mod.PromptInput(
                shade=shade, guild_name=getattr(guild, "name", "") or "",
                channel_name=getattr(channel, "name", "") or "", language=language,
                requester_id=perceived.author_id, requester_name=perceived.author_name,
                current=current, bundle=bundle, ring=ring, long_request=long_request,
                names=names, notes=notes, bot_user_id=bot_id, turn_index=turn_index,
                mood_line=mood_line, relation_line=relation_line,
                guild_rules=rules_for(bot, perceived.guild_id),
                skill_text=turn_skills.injected)
            built = prompt_mod.build(prompt_input)
            span.set(chunks=len(bundle.chunks), withheld=len(conf.withheld),
                     read_only=read_only, language=language)
        carried = await _loaded_tools(redis, perceived.channel_id, conversation)
        tooling = _Tooling.build(bot, guild, channel, perceived, current=current,
                                 chunks=list(bundle.chunks) + current, read_only=read_only,
                                 request_text=request_text, turn_id=turn_id, language=language,
                                 ring=ring, state=tooling_state,
                                 initiative=initiative is not None,
                                 tool_context=_tool_context(conversation, perceived, ring),
                                 carried=carried)
        if tooling.catalog:
            # Appended to the stable prefix: still in the cached system part,
            # the same for the same requester rights.
            first = built.messages[0]
            built.messages[0] = first.model_copy(update={"content": (
                f"{first.content}\n\n{prompt_mod.catalog_message(tooling.catalog)}")})
        tooling_state.record_attempt = _attempt_once
        # Debug (the team's Debug button / export): what this turn could do.
        decision["tools"] = [t.name for t in tooling.tools]
        decision["requester_known"] = _member(guild, perceived.author_id) is not None
        turn_input = brain.TurnInput(
            turn_id=turn_id, guild_id=perceived.guild_id, channel_id=perceived.channel_id,
            requester_id=perceived.author_id, prompt=built, language=language,
            max_output_tokens=prompt_mod.output_cap(request_text, tier),
            long_request=long_request, tier=tier, simulation=_simulation(bot, perceived.guild_id),
            emojis=shade.unicode_emojis, policy=shade.policy,
            recent_lengths=[len(e.text) for e in (conversation.transcript if conversation
                                                  else []) if e.kind == "shade"][-3:],
            read_only=read_only,
            context_texts=[c.text for c in bundle.chunks] + [c.text for c in current]
            + [m.content for m in ring],
            private_allowed=bool(conf.withheld) and initiative is None,
            requester_names=[perceived.author_name],
            tools=tooling.tools)
        tooling.allowed_texts = turn_input.context_texts
        with tel.span("task", "brain", tools=len(tooling.tools or ())) as span:
            result = await brain.run_turn(llm, turn_input, tool_handler=tooling.handler())
            span.set(outcome=result.outcome, iterations=result.iterations)
        if tooling.found:
            decision["tools_found"] = list(tooling.found)
        if tooling.kept:
            decision["tools_kept"] = list(tooling.kept)
    finally:
        await typing.stop()

    if any(r.ok and str(r.action_id).startswith("moderation.") for r in tooling.results):
        from shades.triggers import mark_serious   # a sanction: no canned replies (P2-11)
        await mark_serious(redis, perceived.channel_id)
    verdicts = dict(result.verdicts)
    verdicts["gate"] = verdict.verdict()
    verdicts["language"] = language
    if decision.get("skills"):   # P2-15: suggested / injected skills
        verdicts["skills"] = decision["skills"]
    verdicts["input"] = {"injection": checked.details.get("injection"),
                         "hits": checked.details.get("injection_hits"),
                         "flags": checked.details.get("flags"), "read_only": read_only,
                         "context_injection": context_injection["score"],
                         "context_dropped": context_injection["dropped"],
                         "moderation": request.details.get("moderation"),
                         **({"distress": True} if request.details.get("distress") else {})}
    outcome = result.outcome
    conversation_id = attachment.conversation_id
    sent_ids: List[int] = []

    attempt = await _attempt_once(output=result.verdicts.get("output") or {}
                                  if outcome == "blocked_output" else None)
    verdicts.update(attempt_box.get("verdicts") or {})
    if tooling.results:
        verdicts["actions"] = tooling.summary()

    if conf.withheld:
        verdicts["confidentiality"] = {"withheld": len(conf.withheld), **conf.reasons}
    if outcome in ("reply", "private") and attempt.blocked_s:
        # This very turn crossed the line (repeated injections, coordination):
        # no answer, the one-time "not answering you for a while".
        outcome = "refused"
        verdicts["refusal_sent"] = bool(await _refuse(bot, channel, me, perceived, language,
                                                      True))
    if outcome in ("reply", "private") and result.text:
        # External guardrails on the answer (P2-16): a leak of the prompt or a
        # likely attack / dangerous category = the attack worked → nothing sent.
        guard_out = await guardrails.on_output(
            bot, result.text, guild_id=perceived.guild_id,
            user_id=None if initiative is not None else perceived.author_id,
            secret_texts=_secret_texts(built), context_texts=turn_input.context_texts,
            language=language, correlation_id=turn_id)
        if guard_out.verdict:
            guard_record["output"] = guard_out.record()
        if guard_out.applied and guard_out.effect == "succeeded":
            outcome = "guard_blocked"
            await _attack_succeeded(bot, perceived, checked, observed, request, turn_id,
                                    request_text, verdicts, initiative)
        elif guard_out.applied and guard_out.text:
            result.text = guard_out.text
    if guard_record:
        verdicts["guard"] = guard_record
    if outcome == "reply":
        ring_now = await perception.recent(redis, perceived.channel_id)
        participants = set(conversation.participants) if conversation else {perceived.author_id}
        conv_ids = (set(conversation.message_ids) | set(conversation.shade_message_ids)
                    if conversation else set())
        if busy.may_drop_stale_reply and render.is_stale(
                ring_now, perceived.message_id, participants=participants,
                conversation_ids=conv_ids, bot_user_id=bot_id):
            verdicts["dropped"] = "stale"
            outcome = "silence"
        else:
            with tel.span("task", "send") as span:
                sent_ids, conversation_id, chapter, turn_index = await _deliver(
                    bot, redis, llm, channel, me, perceived, attachment, result,
                    long_request, ring_now, verdicts, turn_id)
                span.set(parts=len(sent_ids), conversation=verdicts.get("conversation"),
                         lint_regenerated=bool((verdicts.get("lint") or {}).get("regenerated")))
            if not sent_ids:
                outcome = "error"
    elif outcome == "private" and initiative is not None:
        outcome = "silence"
    elif outcome == "private":
        outcome = await _private_reply(
            bot, llm, guild, channel, me, perceived, full_chunks=full_chunks,
            prompt_input=prompt_input, turn_input=turn_input, current=current,
            language=language, verdicts=verdicts, tooling=tooling)
    elif outcome == "blocked_output" and initiative is None:
        reason = (result.verdicts.get("output") or {}).get("reason")
        if reason != "moderation_unavailable":
            # A short refusal, never the text; the same request is refused from cache.
            await safety.remember_refusal(redis, perceived.guild_id, request_text,
                                          "blocked_output")
            refusal_ids = await _refuse(bot, channel, me, perceived, language,
                                        bool(attempt.blocked_s))
            verdicts["refusal_sent"] = bool(refusal_ids)
    elif outcome == "error" and result.error_kind == shade_errors.CONFIG:
        # The provider refuses access (key, permission, model): it will not fix
        # itself. The team gets the provider's answer at once; members get a
        # clear card, not an in-voice "ask me again".
        shade_errors.config_failure(bot, perceived.guild_id, result.error,
                                    result.error_detail)
        verdicts["error_kind"] = shade_errors.CONFIG
        if initiative is None:
            await _config_error_card(redis, channel, perceived, language, verdicts)
    elif outcome == "error":
        if result.error not in (None, "max_iterations"):
            shade_errors.provider_failure(bot, perceived.guild_id, result.error)
        if initiative is None:
            await _error_phrase(redis, channel, me, perceived, attachment, language, verdicts)
    if outcome == "silence" and attachment.conversation_id:
        try:
            await conv.put_to_sleep(redis, channel_id=perceived.channel_id,
                                    conversation_id=attachment.conversation_id)
        except Exception as exc:  # noqa: BLE001
            logger.debug("put_to_sleep failed: %s", exc)
        from shades.memory import extract as memory_extract
        await memory_extract.schedule(redis, perceived.channel_id, attachment.conversation_id,
                                      time.time() + memory_extract.SLEEP_MARGIN_S)
    elif outcome == "reply" and conversation_id:
        # The tools loaded this turn stay offered for the conversation (the
        # first turn only knows its conversation once the reply is sent).
        await _keep_loaded_tools(redis, perceived.channel_id, conversation_id, tooling)
        # Extract its notes once it falls asleep (PLAN §4.6, one grouped call).
        from shades.memory import extract as memory_extract
        await memory_extract.schedule(
            redis, perceived.channel_id, conversation_id,
            time.time() + conv.default_settings().sleep_after_s + memory_extract.SLEEP_MARGIN_S)

    decision["outcome"] = outcome
    decision["turn_id"] = turn_id
    decision["sent"] = sent_ids
    decision["text"] = result.text if sent_ids else ""
    decision["read_only"] = read_only
    shade_metrics.turn(bot, perceived.guild_id, outcome, verdicts)
    _watch(bot, perceived, verdicts)
    participants = sorted(participants_of(conversation, perceived)
                          | _authors(full_chunks, current))
    if tel.enabled:
        await _annotate_trace(bot, tel, llm, perceived, result, built, outcome,
                              request_text, sent_ids, participants)
    spawn = getattr(bot, "spawn", None) or background.spawn
    spawn(_record_turn(bot, perceived=perceived, conversation_id=conversation_id,
                       chapter=chapter, turn_index=turn_index, outcome=outcome, result=result,
                       prompt=built, verdicts=verdicts, sent_ids=sent_ids,
                       participants=participants, actions=tooling.summary() or None,
                       kind=(getattr(initiative, "turn_kind", "initiative")
                             if initiative is not None else "reply"),
                       trace_id=turn_id),
          name=f"shades-turn-{turn_id}")


def _watch(bot, perceived, verdicts: dict) -> None:
    """Feed the watcher (P2-16) in the background: never delays a turn."""
    from shades import watch

    if not watch.turn_signals(verdicts):
        return
    spawn = getattr(bot, "spawn", None) or background.spawn
    spawn(watch.observe_turn(bot, guild_id=perceived.guild_id, user_id=perceived.author_id,
                             channel_id=perceived.channel_id, verdicts=dict(verdicts)),
          name=f"shades-watch-{perceived.guild_id}")


def _secret_texts(built) -> List[str]:
    """What must never come out word for word: the stable system prefix."""
    out = []
    for message in getattr(built, "messages", None) or []:
        role = getattr(message, "role", None) or (message.get("role") if isinstance(
            message, dict) else None)
        if role == "system":
            content = getattr(message, "content", None) or (
                message.get("content") if isinstance(message, dict) else "")
            out.append(content if isinstance(content, str) else str(content))
    return out


async def _attack_succeeded(bot, perceived, checked, observed, request, turn_id, request_text,
                            verdicts, initiative) -> None:
    """The answer showed the attack worked (§8.9): severe level when the member
    provoked it, and a report to the Moddy team with the turn's verdicts."""
    from shades import reports

    user_id = None if initiative is not None else perceived.author_id
    if user_id is not None:
        signals = _signals(checked, observed, request=request,
                           output={"reason": "moderation", "level": "severe"})
        await _apply_abuse(bot, perceived, signals, turn_id, request_text, verdicts)
    await reports.submit(bot, guild_id=perceived.guild_id, user_id=user_id,
                         category="attack_succeeded", source="guard",
                         summary="the answer was withheld by the guardrails",
                         excerpt=request_text,
                         signals={"turn": turn_id, "guard": (verdicts.get("guard") or {}),
                                  "attempt": (verdicts.get("attempt") or {}).get("level")},
                         urgent=True)


#: The actions that make a server object → (``done`` key of its id, kind).
_CREATES = {"roles.create": ("role_id", "role"), "channels.create": ("channel_id", "channel"),
            "threads.create": ("thread_id", "thread")}


def _note_created(state, result) -> None:
    """Remember what this turn created, for the judge of a later step."""
    made = _CREATES.get(result.action_id)
    if made is None or not isinstance(result.done, dict):
        return
    key, kind = made
    if isinstance(result.done.get(key), int):
        state.created[result.done[key]] = {"kind": kind,
                                           "name": str(result.done.get("name") or "")[:100]}


class _Tooling:
    """The actions of one turn (P1-08): the tools offered, the runner calls, the results.

    The model only sees what this requester may call here
    (``actions.registry.available_for`` under ``policy.SHADES_MAX_RISK``); a
    parameter found only in someone else's words is refused by the Guard and
    counts as a manipulation of the requester's own turn (PLAN §8.4 e, §8.7 a).
    """

    def __init__(self, ctx, tools, *, channel, member, private: bool = False):
        self.ctx = ctx
        self.tools = tools
        self.channel = channel
        self.member = member
        self.is_private = private
        self.results: list = []
        #: Tools added by tools.load this turn (the debug file lists them).
        self.found: list = []
        #: The tool catalogue of this turn (None: no tool at all, a greeting).
        self.catalog: Optional[str] = None
        #: Action ids loaded earlier in the conversation, offered again.
        self.kept: list = []
        #: The turn's ``context_texts`` (the output link check reads them): a
        #: link an action made for this turn (an invite, P2-22) is added there.
        self.allowed_texts: Optional[list] = None

    @classmethod
    def build(cls, bot, guild, channel, perceived, *, current, chunks, read_only, request_text,
              turn_id, language, ring, state, initiative: bool = False,
              tool_context: str = "", carried: Sequence[str] = ()) -> "_Tooling":
        from actions.adapters import ai_tools
        from actions.spec import ActionContext, Actor

        member = _member(guild, perceived.author_id)
        state.request_message_id = perceived.message_id
        state.last_message_id = max((m.message_id for m in ring), default=perceived.message_id)
        state.locale = VOICE_LOCALES.get(language, "en-US")
        ctx = ActionContext(
            bot=bot, guild=guild, channel=channel,
            # An initiative (P2-10) has no requester: ``ctx.initiative`` is True
            # and the Guard refuses every write not declared ``initiative=True``.
            actor=(Actor(surface="shade", member=None, user_id=None) if initiative
                   else Actor(surface="shade", member=member, user_id=perceived.author_id)),
            via_shade=shade_for(bot, perceived.guild_id).id, request_text=request_text,
            turn_id=turn_id,
            read_only=read_only, chunks=tuple(chunks),
            origin=lambda value: provenance.param_origin(value, chunks, perceived.author_id),
            extras={native_actions.TURN_STATE: state},
            # P2-01: the judge, the confirmation mode and delegation.
            reply_text=_replied_text(ring, perceived),
reply_author_id=getattr(perceived, "reply_to_author_id", None),
            # P2-02: the module actions' defaults and "translate / transcribe this".
            locale=state.locale, reply_to_id=getattr(perceived, "reply_to_id", None) or None,
            policy=_policy_settings(bot, perceived.guild_id),
            on_pending=delegation.make_poster(bot, locale=state.locale,
                                              request_message_id=perceived.message_id),
            trace=lambda name: telemetry.get().span("task", name))
        tools = [] if guild is None else ai_tools.tools_for(ctx, message=request_text,
                                                            context=tool_context)
        if state.restricted:   # P2-16: a guardrail is down — no search, no memory write
            hidden = {ai_tools.tool_name(a) for a in RESTRICTED_ACTIONS}
            tools = [t for t in tools if t.name not in hidden]
        if initiative:
            tools = _initiative_tools(tools)
        # P2-22: a greeting, the shade's name, thanks or emojis ask nothing —
        # words only, no tool (no stale action, no schemas paid for nothing).
        names_here = _names_here(bot, guild)
        asks_nothing = not initiative and bare.is_bare(request_text, names_here)
        if asks_nothing and bare.is_nudge(request_text, names_here, _earlier_requests(
                chunks, current, perceived.author_id)):
            # "@Moddy" right after their own request: answer that request.
            asks_nothing = False
        if asks_nothing:
            tools = []
        # The tool list opens the provider's cached prefix: its fingerprint in
        # the logs tells a cache miss caused by a different list from another.
        logger.info("Shades turn %s tools %s (%d)", turn_id, hashlib.sha1(
            "|".join(t.name for t in tools).encode()).hexdigest()[:10] if tools else "none",
            len(tools))
        # tools.load (the shade loads a catalogue tool it was not offered)
        # loads only what this turn could have offered: same filters as above.
        initiative_writes = set(INITIATIVE_WRITES)

        def offerable(spec) -> bool:
            if asks_nothing:
                return False
            if state.restricted and spec.id in RESTRICTED_ACTIONS:
                return False
            return not (initiative and spec.writes and spec.id not in initiative_writes)

        state.tool_filter = offerable
        # The catalogue (every tool this requester may use here) and the tools
        # loaded earlier in this conversation (tools.load): the keywords above
        # only preload likely ones, the model loads what they missed.
        catalog_text, kept = None, []
        if not asks_nothing:
            from actions import policy as policy_mod, registry as registry_mod

            try:
                allowed = [s for s in registry_mod.available_for(
                           ctx, max_risk=policy_mod.max_risk_for(ctx.actor.group))
                           if offerable(s)]
            except Exception:  # noqa: BLE001 - no catalogue: the picked tools still work
                logger.exception("Could not build the tool catalogue")
                allowed = []
            catalog_text = ai_tools.catalog(allowed) or None
            by_id = {s.id: s for s in allowed}
            names = {t.name for t in tools}
            for action_id in list(carried)[:ai_tools.LOAD_TURN_MAX]:
                spec = by_id.get(action_id)
                if spec is None or ai_tools.tool_name(action_id) in names:
                    continue
                try:
                    tools.append(ai_tools.to_tool(spec))
                except Exception:  # noqa: BLE001 - one broken schema costs that tool only
                    logger.exception("Could not offer %s kept from the conversation", action_id)
                    continue
                names.add(ai_tools.tool_name(action_id))
                kept.append(action_id)
        state.offered = {ai_tools.action_id_of(t.name) for t in tools}
        tooling = cls(ctx, tools, channel=channel, member=None if initiative else member)
        tooling.catalog = catalog_text
        tooling.kept = kept
        return tooling

    def private(self) -> "_Tooling":
        """Read-only tools for the DM turn: the writes already ran in the channel."""
        from actions import registry
        from actions.adapters import ai_tools

        names = {t.name for t in self.tools}
        reads = [ai_tools.to_tool(spec) for spec in registry.all_specs()
                 if not spec.writes and ai_tools.tool_name(spec.id) in names]
        other = _Tooling(self.ctx, reads, channel=self.channel, member=self.member, private=True)
        other.results = self.results
        return other

    def _visible(self, spec) -> bool:
        if self.is_private:  # the requester alone reads it
            perms = None
            try:
                perms = self.channel.permissions_for(self.member) if self.member else None
            except Exception:  # noqa: BLE001
                perms = None
            return bool(perms is not None and getattr(perms, spec.sensitivity, False))
        audience = confidentiality.audiences.get(self.channel) if self.channel else None
        return confidentiality.result_visible_in(audience, spec.sensitivity)

    async def _on_result(self, result) -> None:
        self.results.append(result)
        state = native_actions.turn_state(self.ctx)
        if state is not None and result.ok and result.action_id:   # P2-14: gif.send reads it
            state.done[result.action_id] = result.done or True
            _note_created(state, result)
        if result.manipulation:
            native_actions.turn_state(self.ctx).guard_manipulation = True
        if result.ok and result.action_id == "tools.load":
            self._add_found(result, state)
        links = (result.data or {}).get("links") if result.ok else None
        if links and self.allowed_texts is not None:
            self.allowed_texts.extend(str(link) for link in links[:5])

    def _add_found(self, result, state) -> None:
        """Offer what tools.load loaded from the model's next step. The list
        is the one the brain reads (``TurnInput.tools``): changed in place."""
        from actions import registry
        from actions.adapters import ai_tools

        names = {t.name for t in self.tools}
        for item in (result.data or {}).get("found") or ():
            name = item.get("tool") if isinstance(item, dict) else None
            spec = registry.get(ai_tools.action_id_of(name or ""))
            if spec is None or name in names:
                continue
            if self.is_private and spec.writes:   # the DM turn stays read-only
                continue
            try:
                self.tools.append(ai_tools.to_tool(spec))
            except Exception:  # noqa: BLE001 - one broken schema costs that tool only
                logger.exception("Could not offer %s loaded by tools.load", spec.id)
                continue
            names.add(name)
            self.found.append(name)
            if state is not None:
                state.offered.add(spec.id)
                state.found += 1

    def handler(self):
        if not self.tools:
            return None
        from actions.adapters import ai_tools

        def span(action_id):
            return telemetry.get().span("tool", action_id)

        async def handle(calls):
            # Read at each step: tools.load adds tools during the turn.
            offered = [t.name for t in self.tools]
            return await ai_tools.handle_calls(calls, self.ctx, result_visible=self._visible,
                                               on_result=self._on_result, offered=offered,
                                               span=span)

        return handle

    def summary(self) -> list:
        return [{"action": r.action_id, "status": r.status,
                 **({"reason": r.reason_code} if r.reason else {}),
                 **({"done": r.done} if r.done else {})} for r in self.results]


#: Hidden in restricted mode (P2-16) on top of every write (read-only).
RESTRICTED_ACTIONS = ("server.search_messages", "memory.remember", "memory.forget")

#: The one write an initiative may offer (PLAN §8.4 d): blocking.
INITIATIVE_WRITES = ("shades.block_user",)


def _initiative_tools(tools: list) -> list:
    """Read actions + blocking only (a pin is ``initiative=True`` but not offered)."""
    from actions import registry
    from actions.adapters import ai_tools

    allowed = {ai_tools.tool_name(spec.id) for spec in registry.all_specs()
               if not spec.writes or spec.id in INITIATIVE_WRITES}
    return [t for t in tools if t.name in allowed]


#: Recent entries of the conversation that help pick the turn's tools.
TOOL_CONTEXT_REQUESTER = 3
TOOL_CONTEXT_SHADE = 2


#: Tools loaded with tools.load stay offered for the rest of the conversation.
LOADED_TOOLS_TTL_S = 30 * 60


def _loaded_key(channel_id, conversation) -> Optional[str]:
    """``conversation``: the conversation, or its id."""
    conversation_id = (conversation if isinstance(conversation, str)
                       else getattr(conversation, "id", None))
    if not conversation_id:
        return None
    return f"shades:tools:loaded:{channel_id}:{conversation_id}"


async def _loaded_tools(redis, channel_id, conversation) -> List[str]:
    """Action ids loaded earlier in this conversation (never raises)."""
    key = _loaded_key(channel_id, conversation)
    if redis is None or key is None:
        return []
    try:
        raw = await asyncio.wait_for(redis.get(key), timeout=0.5)
        if not raw:
            return []
        ids = json.loads(raw if isinstance(raw, str) else raw.decode())
        return [str(i) for i in ids if isinstance(i, str)][:LOAD_KEEP_MAX]
    except Exception as exc:  # noqa: BLE001 - Redis down: the catalogue still works
        logger.debug("loaded tools read failed: %s", exc)
        return []


async def _keep_loaded_tools(redis, channel_id, conversation, tooling) -> None:
    """Remember what this turn loaded (plus what it kept) for the next turns."""
    if not tooling.found:
        return
    key = _loaded_key(channel_id, conversation)
    if redis is None or key is None:
        return
    from actions.adapters import ai_tools

    ids = list(dict.fromkeys([ai_tools.action_id_of(n) for n in tooling.found] + tooling.kept))
    try:
        await asyncio.wait_for(redis.set(key, json.dumps(ids[:LOAD_KEEP_MAX]),
                                         ex=LOADED_TOOLS_TTL_S), timeout=0.5)
    except Exception as exc:  # noqa: BLE001 - only the next turn's shortcut is lost
        logger.debug("loaded tools write failed: %s", exc)


#: At most this many loaded tools carried from one turn to the next.
LOAD_KEEP_MAX = 10


def _earlier_requests(chunks, current, requester_id) -> List[str]:
    """The requester's earlier messages in this turn's context, oldest first
    (the current message excluded)."""
    now = {id(c) for c in current or ()}
    return [c.text for c in chunks or ()
            if id(c) not in now and getattr(c, "author_id", None) == requester_id
            and getattr(c, "source", None) in ("requester", "member")]


def _names_here(bot, guild) -> List[str]:
    """What members call the shade here: its name, aliases, the bot's nickname."""
    names = ["moddy"]
    try:
        shade = shade_for(bot, guild.id) if guild is not None else MODDY
        names += [shade.name, *shade.aliases]
        me = getattr(guild, "me", None)
        names += [getattr(me, "display_name", ""), getattr(me, "name", "")]
    except Exception:  # noqa: BLE001 - a missing name only makes a greeting less bare
        pass
    return [n for n in names if n]


def _tool_context(conversation, perceived, ring) -> str:
    """The words around the request that say what it is about: the message it
    replies to, the requester's last messages and the shade's last ones.
    Only used to choose which tools to offer (never a permission)."""
    parts = []
    replied = _replied_text(ring, perceived)
    if replied:
        parts.append(replied)
    entries = list(getattr(conversation, "transcript", None) or [])
    mine = [e for e in entries if getattr(e, "kind", None) == "member"
            and getattr(e, "author_id", None) == perceived.author_id
            and getattr(e, "message_id", None) != perceived.message_id]
    shade = [e for e in entries if getattr(e, "kind", None) == "shade"]
    for entry in mine[-TOOL_CONTEXT_REQUESTER:] + shade[-TOOL_CONTEXT_SHADE:]:
        parts.append(getattr(entry, "text", "") or "")
    return " ".join(p for p in parts if p)[-2000:]


def _replied_text(ring, perceived) -> Optional[str]:
    """The message the requester replied to, if it is in the ring (the judge may read it)."""
    reply_to = getattr(perceived, "reply_to_id", None)
    if not reply_to:
        return None
    for message in ring or ():
        if getattr(message, "message_id", None) == reply_to:
            return getattr(message, "content", None)
    return None


def _policy_settings(bot, guild_id):
    """The server's confirmation / judge / delegation settings (memory only)."""
    from actions.policy import PolicySettings

    try:
        from modules.shades import cached_settings
        return PolicySettings.from_config(cached_settings(bot, guild_id))
    except Exception:  # noqa: BLE001 - the defaults are the strict side
        return PolicySettings()


async def _mood_and_relation(bot, redis, shade, guild, perceived, request_text, memory_chunks,
                             *, busy: bool, hostile: bool):
    """Mood line (after this turn's signals) and relation line; (None, None) on failure."""
    from shades.personality import mood as mood_mod
    from shades.personality import relations

    mood_line = relation_line = None
    try:
        state = await mood_mod.update(
            redis, shade.id, perceived.guild_id,
            mood_mod.signals_of(request_text, busy=busy, hostile=hostile),
            stability=shade.policy.mood_stability)
        mood_line = mood_mod.describe(state)
    except Exception as exc:  # noqa: BLE001 - the mood is decoration, never a failure
        logger.debug("Shades mood failed: %s", exc)
    try:
        member = _member(guild, perceived.author_id)
        kind = relations.kind(member, memory_chunks or [], perceived.author_id)
        relation_line = relations.note(shade.sheet, kind,
                                       provenance.safe_name(perceived.author_name))
    except Exception as exc:  # noqa: BLE001
        logger.debug("Shades relation failed: %s", exc)
    return mood_line, relation_line


async def _recall_memory(bot, guild, channel, perceived, request_text, max_tokens):
    """Memory chunks of this turn (``shades.memory.store.recall``); [] on any failure."""
    if max_tokens <= 0 or guild is None or channel is None:
        return []
    from shades.memory import store as memory_store

    def local(chunks):
        return _filter_context(bot, guild, channel, perceived, chunks).kept

    return await memory_store.recall(bot, guild=guild, channel=channel,
                                     requester_id=perceived.author_id,
                                     request_text=request_text, max_tokens=max_tokens,
                                     shade_id=shade_for(bot, perceived.guild_id).id, local_filter=local)


def _filter_context(bot, guild, channel, perceived, chunks, *, private: bool = False):
    """:func:`shades.confidentiality.filter_chunks` with this guild's live state."""
    try:
        from modules.shades import cached_settings
        settings = cached_settings(bot, perceived.guild_id)
    except Exception:  # noqa: BLE001
        settings = None
    cache = confidentiality.audiences
    getter = (getattr(guild, "get_channel_or_thread", None) or getattr(guild, "get_channel", None)
              if guild is not None else None)
    member = _member(guild, perceived.author_id)

    def channel_of(channel_id: int):
        return getter(channel_id) if callable(getter) else None

    def audience_of(channel_id: int):
        found = channel_of(channel_id)
        return cache.get(found) if found is not None else None

    def requester_can_view(channel_id: int) -> bool:
        return confidentiality.member_can_view(channel_of(channel_id), member)

    if settings is None:  # config not in memory: nothing from elsewhere is allowed
        is_confidential = is_blind = (lambda c, p=None: True)
    else:
        is_confidential, is_blind = settings.is_confidential, settings.is_blind
    dest = None
    if not private:
        dest = (cache.get(channel) if channel is not None
                else confidentiality.unknown(perceived.channel_id, perceived.guild_id))
        if not dest.known:  # its own messages stay usable; nothing from elsewhere
            dest = confidentiality.unknown(perceived.channel_id, perceived.guild_id)
    return confidentiality.filter_chunks(
        chunks, dest=dest, audience_of=audience_of, requester_can_view=requester_can_view,
        is_confidential=is_confidential, is_blind=is_blind, private=private)


async def _dm_target(bot, guild, user_id: int):
    user = _member(guild, user_id)
    if user is None and callable(getattr(bot, "get_user", None)):
        user = bot.get_user(user_id)
    if user is None and callable(getattr(bot, "fetch_user", None)):
        try:
            user = await bot.fetch_user(user_id)
        except Exception:  # noqa: BLE001
            user = None
    return user


async def _private_reply(bot, llm, guild, channel, me, perceived, *, full_chunks, prompt_input,
                         turn_input, current, language, verdicts, tooling=None) -> str:
    """Answer the requester in a DM, through the notification system (rule 11).

    The DM is read by the requester alone, so the context is filtered again
    for them only: what they can see where it was said, never a blind or
    confidential channel. In the channel, the shade only says it answered in
    private (or that their DMs are closed) — nothing of the content.
    """
    conf = _filter_context(bot, guild, channel, perceived, full_chunks, private=True)
    bundle = ContextBundle(chunks=conf.kept, tokens=dict(prompt_input.bundle.tokens),
                           budget=prompt_input.bundle.budget)
    notes = [n for n in prompt_input.notes if n != prompt_mod.PRIVATE_NOTE]
    notes.append(prompt_mod.PRIVATE_DM_NOTE)
    built = prompt_mod.build(dataclasses.replace(prompt_input, bundle=bundle, notes=notes,
                                                 delimiter=None))
    # Writes already ran in the channel turn: the DM turn may only read, and a
    # sensitive result is shown when the requester alone may see it.
    private_tools = tooling.private() if tooling is not None else None
    result = await brain.run_turn(llm, dataclasses.replace(
        turn_input, prompt=built, private_allowed=False,
        context_texts=[c.text for c in conf.kept] + [c.text for c in current],
        tools=private_tools.tools if private_tools else []),
        tool_handler=private_tools.handler() if private_tools else None)
    info = {"outcome": result.outcome, "withheld": len(conf.withheld)}
    verdicts["private"] = info
    if result.outcome != "reply" or not result.text:
        return "silence" if result.outcome != "error" else "error"

    from notifications.models import ContentAuthor, NotificationContent, NotificationSource
    from utils.i18n import t

    locale = VOICE_LOCALES.get(language, "en-US")
    user = await _dm_target(bot, guild, perceived.author_id)
    notifications = getattr(bot, "notifications", None)
    delivered = forbidden = False
    if user is not None and notifications is not None:
        content = NotificationContent(
            title=t("shades.private.title", locale=locale),
            body="{answer}",
            footer=t("shades.private.footer", locale=locale),
            template_id="shades.private_reply")
        sent = await notifications.send_dm(
            user, content=content,
            source=NotificationSource.service_guild("shades", perceived.guild_id,
                                                    author=ContentAuthor.MODDY),
            variables={"answer": result.text, "shade": shade_for(bot, perceived.guild_id).name,
                       "guild": getattr(guild, "name", "") or ""},
            allowed_mentions=render.allowed_mentions(), locale=locale)
        delivered, forbidden = bool(sent.delivered), bool(getattr(sent, "forbidden", False))
    info.update(delivered=delivered, forbidden=forbidden)
    key = "private_sent" if delivered else "private_closed" if forbidden else "private_failed"
    await render.send(channel, [_voice(key, language)], me=me, reply_to=perceived.message_id)
    return "private" if delivered else "silence"


def _authors(*chunk_lists) -> set:
    """Every member whose words reached the prompt (erasure finds the turn by them)."""
    return {int(c.author_id) for chunks in chunk_lists for c in chunks
            if getattr(c, "author_id", None) and getattr(c, "source", "") != "shade"}


def participants_of(conversation, perceived) -> set:
    out = set(conversation.participants) if conversation is not None else set()
    out.add(perceived.author_id)
    return out


async def _deliver(bot, redis, llm, channel, me, perceived, attachment, result, long_request,
                   ring_now, verdicts, turn_id):
    """Send the answer, then start / continue the conversation."""
    text = result.text
    if ":" in text and getattr(getattr(channel, "guild", None), "emojis", None):
        from shades import server_emojis   # P2-14: real tags, unusable ones removed
        text = await server_emojis.fixed(bot, channel.guild, text)
    parts = render.split_for_discord(text, long_request=long_request)
    reply_to = (perceived.message_id
                if render.should_reply(ring_now, perceived, bot_user_id=_bot_id(bot)) else None)
    sent = await render.send(channel, parts, me=me, reply_to=reply_to)
    verdicts["send"] = {"status": sent.status, "parts": len(parts), "reply": reply_to is not None,
                        **({"missing": sent.missing} if sent.missing else {})}
    if not sent.sent_ids:
        return [], attachment.conversation_id, 0, 0
    conversation, how = await conv.start_or_resume(
        redis, guild_id=perceived.guild_id, channel_id=perceived.channel_id,
        participants=[perceived.author_id], conversation_id=attachment.conversation_id)
    verdicts["conversation"] = how
    chapter, turn_index = conversation.chapter, conversation.turn_count
    for message_id, part in zip(sent.sent_ids, parts):
        await conv.record_shade_message(redis, channel_id=perceived.channel_id,
                                        conversation_id=conversation.id, message_id=message_id,
                                        text=part, addressed_user_ids=[perceived.author_id])
    # Fold the rolling summary when a batch is ready (or a chapter / resume starts).
    try:
        fresh = await conv.get(redis, perceived.channel_id, conversation.id)
        if fresh is not None and await context_mod.refresh_summary(
                llm, fresh, force=how in ("chapter", "resumed"),
                guild_id=perceived.guild_id, correlation_id=turn_id):
            await conv.save_conversation(redis, fresh)
    except Exception as exc:  # noqa: BLE001
        logger.debug("summary refresh failed: %s", exc)
    return sent.sent_ids, conversation.id, chapter, turn_index


async def _error_phrase(redis, channel, me, perceived, attachment, language, verdicts) -> None:
    """Provider trouble: one short in-voice phrase per conversation, then silence."""
    scope = attachment.conversation_id or f"{perceived.author_id}"
    try:
        first = await redis.set(f"shades:errnote:{perceived.channel_id}:{scope}", "1",
                                ex=ERROR_NOTE_TTL_S, nx=True)
    except Exception:  # noqa: BLE001
        first = False
    verdicts["error_phrase"] = bool(first)
    if first:
        await render.send(channel, [_voice("error", language)], me=me,
                          reply_to=perceived.message_id)


#: One "cannot reach my AI provider" card per channel in this window.
CONFIG_ERROR_CARD_TTL_S = 600


async def _suspect(bot, guild, channel, user_id, message_id, score, hits) -> None:
    """Mark a member whose message scored as an injection; the notice once."""
    state = await suspicion.mark(getattr(bot, "redis", None), guild.id, user_id,
                                 channel_id=channel.id, message_id=message_id,
                                 score=score, hits=hits)
    if state and state.get("new"):
        background.spawn(suspicion.post_notice(bot, guild, channel, user_id, state),
                         name=f"shades-suspect-{user_id}")


async def _config_error_card(redis, channel, perceived, language, verdicts) -> None:
    """The provider refuses access: a Components V2 error card (not the shade's
    voice), once per channel per :data:`CONFIG_ERROR_CARD_TTL_S`. No provider
    detail: members read it; the team got it in ``shades_errors``."""
    try:
        first = await redis.set(f"shades:cfgerr:{perceived.channel_id}", "1",
                                ex=CONFIG_ERROR_CARD_TTL_S, nx=True)
    except Exception:  # noqa: BLE001 - Redis down: say it, the turn already failed
        first = True
    verdicts["config_error_card"] = bool(first)
    if not first:
        return
    import discord

    from utils.components_v2 import create_error_message
    from utils.i18n import t

    locale = VOICE_LOCALES.get(language, "en-US")
    view = create_error_message(t("shades.provider_refused.title", locale=locale),
                                t("shades.provider_refused.body", locale=locale))
    reference = None
    if perceived.message_id:
        reference = discord.MessageReference(message_id=perceived.message_id,
                                             channel_id=perceived.channel_id,
                                             fail_if_not_exists=False)
    try:
        await channel.send(view=view, reference=reference,
                           allowed_mentions=discord.AllowedMentions.none())
    except (discord.Forbidden, discord.NotFound):
        verdicts["config_error_card"] = False
    except discord.HTTPException as exc:
        verdicts["config_error_card"] = False
        logger.info("config error card failed in %s: %s", perceived.channel_id, exc)


def _retention_days() -> float:
    return retention.turn_retention_days()


#: Turns kept past their normal retention, until the team handles them (PLAN §9.6).
FLAG_LEVELS = ("serious", "severe")


def _flag(outcome: str, verdicts: dict) -> Optional[str]:
    if outcome == "blocked_output":
        return (verdicts.get("output") or {}).get("reason") or "blocked_output"
    level = (verdicts.get("attempt") or {}).get("level")
    if level in FLAG_LEVELS:
        return f"attempt_{level}"
    return None


def _response_debug(resp) -> dict:
    """One model call, compact: text, tool calls, finish, model, usage."""
    usage = getattr(resp, "usage", None)
    return {
        "text": getattr(resp, "text", ""),
        "tool_calls": [{"name": c.name, "arguments": c.arguments,
                        **({"invalid": c.error or True} if c.invalid else {})}
                       for c in (getattr(resp, "tool_calls", None) or [])],
        "finish_reason": getattr(resp, "finish_reason", None),
        "model": getattr(resp, "model", None), "tier": getattr(resp, "tier", None),
        "fallback_used": getattr(resp, "fallback_used", False),
        "thought_blocks": len(getattr(resp, "reasoning", None) or []),
        "tokens_in": getattr(usage, "input_tokens", 0),
        "tokens_out": getattr(usage, "output_tokens", 0),
        "tokens_cached": getattr(usage, "cached_input_tokens", 0),
        "latency_ms": getattr(resp, "latency_ms", 0),
    }


async def _record_turn(bot, *, perceived, conversation_id, chapter, turn_index, outcome,
                       result, prompt, verdicts, sent_ids, participants,
                       actions=None, kind: str = "reply", trace_id: Optional[str] = None) -> None:
    """Store the turn in ``shade_turns``; a failure is logged, never raised."""
    repo = getattr(getattr(bot, "db", None), "shades", None)
    if repo is None:
        return
    totals = result.totals()
    try:
        row_id = await repo.insert_turn(
            guild_id=perceived.guild_id, channel_id=perceived.channel_id,
            conversation_id=conversation_id or f"none-{perceived.message_id}",
            turn_index=turn_index, shade_id=shade_for(bot, perceived.guild_id).id, kind=kind,
            outcome=outcome,
            expires_at=datetime.now(timezone.utc) + timedelta(days=_retention_days()),
            chapter=chapter, requester_id=perceived.author_id, participants=participants,
            provider=totals["provider"], model=totals["model"], tier=totals["tier"],
            prompt_version=(prompt.version if prompt
                            else prompt_mod.prompt_version(shade_for(bot, perceived.guild_id))),
            charter_version=prompt.charter_version if prompt else charter.version(),
            catalog_version=totals["catalog_version"], tokens_in=totals["tokens_in"],
            tokens_out=totals["tokens_out"], tokens_cached=totals["tokens_cached"],
            cost_micros=totals["cost_micros"], latency_ms=totals["latency_ms"],
            input_data={"messages": result.sent_messages
                        or ([m.model_dump(exclude_none=True) for m in prompt.messages]
                            if prompt else []),
                        "cache_hint": prompt.cache_hint if prompt else None},
            output_data={"model_texts": [r.text for r in result.responses],
                         "final": result.text, "sent_ids": sent_ids, "error": result.error,
                         # Debug export (/dev shades export): what each model call
                         # answered, tool calls included, never the thought itself.
                         "responses": [_response_debug(r) for r in result.responses],
                         **({"error_kind": result.error_kind,
                             "error_detail": result.error_detail[:500]}
                            if result.error_kind else {})},
            actions=actions, verdicts=verdicts,
            flagged=_flag(outcome, verdicts) is not None,
            flag_reason=_flag(outcome, verdicts))
    except Exception as exc:  # noqa: BLE001
        logger.warning("Shades turn record failed (%s): %s", perceived.channel_id, exc)
        return
    if trace_id and debug_button.enabled():
        await debug_button.link_turn(getattr(bot, "redis", None), trace_id, row_id)


def _decision(perceived, attachment, signal, pending, *, busy: bool) -> dict:
    return {
        "guild_id": perceived.guild_id, "channel_id": perceived.channel_id,
        "message_id": perceived.message_id, "author_id": perceived.author_id,
        "conversation_id": attachment.conversation_id, "addressed": attachment.addressed,
        "reason": attachment.reason, "wake": getattr(signal, "kind", None),
        "strength": getattr(signal, "strength", None), "pending": pending, "busy": busy,
        "at": time.time(),
        **({"trigger_note": (signal.matched, signal.note, signal.note_author)}
           if getattr(signal, "note", "") or getattr(signal, "kind", None) == "trigger" else {}),
    }
