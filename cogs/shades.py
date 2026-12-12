"""Shades listener: perception and wake-up (PLAN §4.1 ter, §4.6, §8.4).

Every guild message goes through :meth:`ShadesListener.on_message`. The
filters run **cheapest first** and the hot path makes **no SQL query**: the
module state and config come from the module manager's memory
(``modules.shades.cached_settings``), the opt-out / block / suspension checks
read Redis caches (``shades/blocks.py``, ``shades/privacy.py``).

Order (each step exits early):

1. Shades unavailable here (switch, test servers), a DM.
2. Module not active / simulation in this guild (cache only; a cold cache is
   warmed in the background and this message is missed).
3. Author is a bot or a webhook (including Moddy itself).
4. :func:`staff.framework.routing.claims_message` does not give it to the shade.
5. Channel ignored or blind (thread → parent), or a Brocoli channel.
6. Channel type not perceived (categories, DMs, …).
7. Author opted out (``shades/privacy.py``, Redis SETs) → nothing stored,
   nothing answered.
8. Perceive + push to the channel ring buffer (Redis).
9. Author blocked or guild suspended → stored, never woken.
10. Wake detection → ``services.shades_service.on_wake`` in the background;
    any other stored message → ``shades_service.on_message`` (conversation
    attachment, attention — P1-04).

Any exception is caught and logged: a failure here never reaches another
listener or another guild.

Also here (P1-07): the channel audiences used by the confidentiality check
(``shades/confidentiality.py``) are dropped on channel / role / thread events,
and an hourly loop deletes expired records (``shades/retention.py``).
"""

from __future__ import annotations

import logging
import os
from typing import Optional

import datetime

import discord
from discord.ext import commands, tasks

import config
from utils import background

from shades import is_available
from shades import blocks, confidentiality, perception, privacy, retention, telemetry, wake
from shades import metrics as shade_metrics

#: Nightly memory consolidation (UTC), a quiet hour.
MEMORY_NIGHT_TIME = datetime.time(hour=4, minute=10, tzinfo=datetime.timezone.utc)

logger = logging.getLogger("moddy.cogs.shades")

#: Listener steps after which a call still gets the team "no answer" card
#: (temporary Debug button). "inactive", "staff", "bot"… never do.
DEBUG_FILTERED_STEPS = ("channel_excluded", "channel_type", "opted_out", "blocked",
                        "shade_unknown", "brocoli")
DEBUG_FILTERED_EVERY_S = 20


def _brocoli_channel(channel_id: int) -> bool:
    try:
        from cogs.brocoli_chat import is_known_brocoli_channel
    except Exception:  # noqa: BLE001 - Brocoli not loadable: nothing to skip
        return False
    return is_known_brocoli_channel(channel_id)


async def _sync_skills(bot) -> None:
    from shades import skills

    await skills.sync_common(bot)


class ShadesListener(commands.Cog):
    """Perceives guild messages for the shade and wakes it when called."""

    def __init__(self, bot):
        self.bot = bot
        self._warming: set[int] = set()
        # A guild suspended by the Moddy team gets no AI call at all, from any
        # feature: the gateway asks shades/blocks.py (PLAN §8.7 a bis).
        gateway = getattr(bot, "gateway", None)
        if gateway is not None and hasattr(gateway, "set_ai_suspension_check"):
            gateway.set_ai_suspension_check(blocks.gateway_check(bot))
        # Telemetry (P1-09): no-op unless SHADES_TELEMETRY=datadog. The gateway
        # feeds the llm spans and the Shades spend counter through its hook.
        telemetry.configure()
        llm = getattr(gateway, "llm", None)
        if llm is not None and hasattr(llm, "set_telemetry_hook"):
            llm.set_telemetry_hook(shade_metrics.llm_hook(bot))
        # P2-18: server API keys exist only with a master key (imported only then).
        if llm is not None and os.environ.get("GUILD_AI_KEYS_MASTER_KEY"):
            from shades import own_key
            own_key.install(bot)

    async def cog_load(self):
        if not self.retention_loop.is_running():
            self.retention_loop.start()
        for loop in (self.memory_extract_loop, self.memory_night_loop, self.initiative_loop,
                     self.wakeup_loop):
            if not loop.is_running():
                loop.start()
        telemetry.get().start(getattr(self.bot, "spawn", None))
        if getattr(config, "SHADES_ENABLED", False) and hasattr(self.bot, "spawn"):
            # P2-15: copy the common skills (shades/skills/*.md) into shade_skills
            # for the dashboard; idempotent, imported only here (RAM budget).
            self.bot.spawn(_sync_skills(self.bot), name="shades-skills-sync")

    async def cog_unload(self):
        if self.retention_loop.is_running():
            self.retention_loop.cancel()
        for loop in (self.memory_extract_loop, self.memory_night_loop, self.initiative_loop,
                     self.wakeup_loop):
            if loop.is_running():
                loop.cancel()
        gateway = getattr(self.bot, "gateway", None)
        if gateway is not None and hasattr(gateway, "set_ai_suspension_check"):
            gateway.set_ai_suspension_check(None)
        llm = getattr(gateway, "llm", None)
        if llm is not None and hasattr(llm, "set_telemetry_hook"):
            llm.set_telemetry_hook(None)
        if llm is not None and hasattr(llm, "set_guild_key_provider"):
            llm.set_guild_key_provider(None)
        try:
            await telemetry.get().stop()
        except Exception as exc:  # noqa: BLE001 - unloading never fails on telemetry
            logger.debug("telemetry stop failed: %s", exc)

    # ----------------------------------------------------------------- #
    # Helpers
    # ----------------------------------------------------------------- #

    def _settings(self, guild_id: int):
        from modules.shades import cache_is_cold, cached_settings

        settings = cached_settings(self.bot, guild_id)
        if settings is None and cache_is_cold(self.bot, guild_id):
            self._warm(guild_id)
        return settings

    def _warm(self, guild_id: int) -> None:
        manager = getattr(self.bot, "module_manager", None)
        if manager is None or guild_id in self._warming or not hasattr(self.bot, "spawn"):
            return
        self._warming.add(guild_id)

        async def _load():
            try:
                await manager.get_module_instance(guild_id, "shades")
            finally:
                self._warming.discard(guild_id)

        self.bot.spawn(_load(), name=f"shades-warm-{guild_id}")

    @staticmethod
    def _parent_id(channel) -> Optional[int]:
        return getattr(channel, "parent_id", None) if isinstance(
            getattr(channel, "parent_id", None), int) else None

    def _bot_user_id(self) -> Optional[int]:
        user = getattr(self.bot, "user", None)
        return getattr(user, "id", None)

    # ----------------------------------------------------------------- #
    # Messages
    # ----------------------------------------------------------------- #

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        try:
            step = await self.handle_message(message)
            if step in DEBUG_FILTERED_STEPS:
                await self._debug_filtered(message, step)
        except Exception:  # noqa: BLE001 - never leak into other listeners
            logger.exception("Shades listener failed on message %s",
                             getattr(message, "id", "?"))

    def _is_call(self, message) -> bool:
        """Mention, reply to Moddy or the shade's name: what ``wake.detect`` sees."""
        from types import SimpleNamespace

        from services.shades_service import shade_for

        bot_id = self._bot_user_id()
        if bot_id is None:
            return False
        _reply_id, reply_author = perception._reply_target(message)
        probe = SimpleNamespace(mentions_bot=perception._mentions_bot(message, bot_id),
                                reply_to_author_id=reply_author,
                                content=getattr(message, "content", "") or "")
        names = shade_for(self.bot, message.guild.id).wake_names()
        return wake.detect(probe, names, bot_id) is not None

    async def _debug_filtered(self, message, step: str) -> None:
        """Temporary team Debug button (shades/debug_button.py): the shade was
        called but a listener filter stopped the message before any turn."""
        from shades import debug_button

        if not debug_button.enabled() or not self._is_call(message):
            return
        redis = getattr(self.bot, "redis", None)
        if redis is None:
            return
        channel = message.channel
        try:
            # One card per channel every few seconds: a blocked member cannot
            # make Moddy post a card per message.
            if not await redis.set(f"shades:debug:filtered:{channel.id}", "1",
                                   ex=DEBUG_FILTERED_EVERY_S, nx=True):
                return
        except Exception:  # noqa: BLE001
            return
        import time
        import uuid

        debug_id = uuid.uuid4().hex
        author = message.author
        outcome = f"filtered_{step}"
        await debug_button.save(redis, debug_id, {
            "guild_id": message.guild.id, "channel_id": channel.id,
            "message_id": message.id, "author_id": author.id,
            "author_name": getattr(author, "display_name", None), "outcome": outcome,
            # No excerpt: an ignored channel / an opted-out member is never read.
            "filtered": step, "at": time.time()})
        from services import shades_debug
        from services.shades_service import VOICE_LOCALES, _language, shade_for
        from utils.shades_debug_views import post_no_answer

        until = None
        if step == "blocked":
            until = await shades_debug.block_expiry(self.bot, author.id, message.guild.id)
        locale = None
        # An ignored channel / an opted-out member is never read, not even
        # for its language: the server's language then.
        if step not in ("channel_excluded", "opted_out", "brocoli"):
            try:
                language = await _language(self.bot, message.guild,
                                           [getattr(message, "content", "") or ""])
                locale = VOICE_LOCALES.get(language)
            except Exception:  # noqa: BLE001
                locale = None
        await post_no_answer(self.bot, channel, debug_id=debug_id, outcome=outcome,
                             reply_to=message.id,
                             name=shade_for(self.bot, message.guild.id).name,
                             locale=locale, until=until)

    async def handle_message(self, message) -> Optional[str]:
        """Run the filters; returns the step that stopped (tests) or "woken"/"stored"."""
        guild = getattr(message, "guild", None)
        if guild is None or not is_available(guild.id):
            return "unavailable"
        settings = self._settings(guild.id)
        if settings is None:
            return "inactive"
        author = message.author
        if getattr(author, "bot", False) or getattr(message, "webhook_id", None):
            return "bot"

        from staff.framework.routing import Route, claims_message
        if await claims_message(self.bot, message) is not Route.SHADE:
            return "staff"

        channel = message.channel
        parent_id = self._parent_id(channel)
        if not settings.perceives(channel.id, parent_id=parent_id):
            return "channel_excluded"
        if _brocoli_channel(channel.id) or (parent_id and _brocoli_channel(parent_id)):
            return "brocoli"
        kind = perception.channel_kind(channel)
        if kind is None:
            return "channel_type"

        if await privacy.is_opted_out(author.id, guild.id, bot=self.bot):
            return "opted_out"

        bot_id = self._bot_user_id()
        perceived = perception.perceive(message, bot_id, kind=kind)
        await perception.push(getattr(self.bot, "redis", None), perceived)

        if (await blocks.is_guild_suspended(guild.id, bot=self.bot)
                or await blocks.is_blocked(author.id, guild.id, bot=self.bot)):
            return "blocked"

        # A reply to an approval request (P2-01): approved / refused in plain
        # words, checked by the isolated judge; not a turn of its own.
        if perceived.reply_to_id and perceived.reply_to_author_id == bot_id:
            from shades import delegation
            if (await delegation.is_request_message(getattr(self.bot, "redis", None),
                                                    perceived.reply_to_id)
                    and await delegation.on_reply(self.bot, guild, channel, perceived)):
                return "approval"

        # The server's shade (P2-09): its name and aliases wake it up. Memory,
        # then Redis; Postgres only when Redis has no entry (once a day).
        from shades.custom import resolve
        shade = resolve.shade_in(await resolve.get(self.bot, guild.id), settings.shade_id)
        if shade is None:
            # A custom shade not known yet: silence rather than the wrong identity.
            return "shade_unknown"

        from services import shades_service
        signal = wake.detect(perceived, shade.wake_names(), bot_id)
        # Server triggers (P2-11): wake words / canned replies, imported only here.
        if signal is None and (settings.model_extra or {}).get("triggers"):
            from services import shades_triggers
            self.bot.spawn(shades_triggers.on_candidate(self.bot, perceived),
                           name=f"shades-trig-{perceived.message_id}")
            return "trigger_check"
        if signal is not None and signal.kind != wake.KIND_NAME:
            # A mention / reply: count the nickname used, if any (P2-11).
            from services import shades_triggers
            self.bot.spawn(shades_triggers.on_call(self.bot, perceived, signal),
                           name=f"shades-wake-{perceived.message_id}")
            return "woken"
        if signal is None:
            # Attention, conversation transcript (P1-04): Redis only.
            self.bot.spawn(shades_service.on_message(self.bot, perceived),
                           name=f"shades-msg-{perceived.message_id}")
            return "stored"
        self.bot.spawn(shades_service.on_wake(self.bot, perceived, signal),
                       name=f"shades-wake-{perceived.message_id}")
        return "woken"

    # ----------------------------------------------------------------- #
    # Edits and deletions: keep the ring truthful
    # ----------------------------------------------------------------- #

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload):
        try:
            guild_id = getattr(payload, "guild_id", None)
            if guild_id is None or self._settings(guild_id) is None:
                return
            message = getattr(payload, "message", None)
            if message is None or getattr(message, "guild", None) is None:
                return
            if getattr(message.author, "bot", False):
                return
            kind = perception.channel_kind(message.channel)
            if kind is None:
                return
            perceived = perception.perceive(message, self._bot_user_id(), kind=kind)
            await perception.update(getattr(self.bot, "redis", None), perceived)
        except Exception:  # noqa: BLE001
            logger.exception("Shades edit handling failed")

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload):
        """A reaction on the shade's last message ends that member's attention."""
        try:
            guild_id = getattr(payload, "guild_id", None)
            if guild_id is None or self._settings(guild_id) is None:
                return
            if payload.user_id == self._bot_user_id():
                return
            member = getattr(payload, "member", None)
            if member is not None and getattr(member, "bot", False):
                return
            from services import shades_service
            await shades_service.on_reaction(self.bot, channel_id=payload.channel_id,
                                             message_id=payload.message_id,
                                             user_id=payload.user_id)
        except Exception:  # noqa: BLE001
            logger.exception("Shades reaction handling failed")

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload):
        try:
            guild_id = getattr(payload, "guild_id", None)
            if guild_id is None or not is_available(guild_id):
                return
            await perception.remove(getattr(self.bot, "redis", None),
                                    payload.channel_id, payload.message_id)
        except Exception:  # noqa: BLE001
            logger.exception("Shades delete handling failed")


    # ----------------------------------------------------------------- #
    # Retention (PLAN §9.6): hourly, every iteration guarded (rule 13)
    # ----------------------------------------------------------------- #

    @tasks.loop(hours=1)
    async def retention_loop(self):
        try:
            repo = getattr(getattr(self.bot, "db", None), "shades", None)
            await retention.sweep(repo, self.bot)
        except Exception:  # noqa: BLE001 - an iteration never stops the loop
            logger.exception("Shades retention sweep failed")
        if os.environ.get("SHADES_CREDITS_ENABLED", "").strip().lower() in (
                "1", "true", "yes", "on"):
            # P2-19: rebuild / verify the cached credit balances from the ledger.
            try:
                from shades import credits
                await credits.verify_all(self.bot)
            except Exception:  # noqa: BLE001 - an iteration never stops the loop
                logger.exception("Shades credits verification failed")

    @retention_loop.before_loop
    async def _before_retention(self):
        wait = getattr(self.bot, "wait_until_ready", None)
        if wait is not None:
            await wait()

    # ----------------------------------------------------------------- #
    # Memory (PLAN §4.6, §9.4, §14.2, P2-06)
    # ----------------------------------------------------------------- #

    @tasks.loop(minutes=1)
    async def memory_extract_loop(self):
        """Notes of the conversations that fell asleep (one grouped call each)."""
        if not getattr(config, "SHADES_ENABLED", False):
            return
        try:
            from shades.memory import extract
            await extract.run_due(self.bot)
        except Exception:  # noqa: BLE001 - an iteration never stops the loop
            logger.exception("Shades memory extraction loop failed")

    @tasks.loop(time=MEMORY_NIGHT_TIME)
    async def memory_night_loop(self):
        """Nightly consolidation: expired notes, caps, missing embeddings."""
        try:
            from shades.memory import store
            result = await store.consolidate(self.bot)
            logger.info("Shades memory consolidation: %s", result)
        except Exception:  # noqa: BLE001
            logger.exception("Shades memory consolidation failed")

    @tasks.loop(minutes=5)
    async def initiative_loop(self):
        """Initiatives the sweep finds (P2-10): a question left unanswered, a dead
        channel. Imports nothing unless a server has initiatives on."""
        if not getattr(config, "SHADES_ENABLED", False):
            return
        try:
            from services import shades_service
            if not any(shades_service._initiatives_on(self.bot, gid)
                       for gid in (getattr(config, "SHADES_GUILD_IDS", ()) or ())):
                return
            from services import shades_initiative
            await shades_initiative.sweep(self.bot)
        except Exception:  # noqa: BLE001 - an iteration never stops the loop
            logger.exception("Shades initiative sweep failed")

    @tasks.loop(seconds=30)
    async def wakeup_loop(self):
        """Scheduled wake-ups due now (P2-12): one indexed query, rows claimed once.
        Also answers the asks a dead turn left behind (restart, crash)."""
        if getattr(config, "SHADES_ENABLED", False) and getattr(self.bot, "redis", None):
            try:
                from services import shades_service
                await shades_service.sweep_asks(self.bot)
            except Exception:  # noqa: BLE001 - an iteration never stops the loop
                logger.exception("Shades ask sweep failed")
        if not getattr(config, "SHADES_ENABLED", False) or getattr(
                getattr(self.bot, "db", None), "wakeups", None) is None:
            return
        try:
            from services import shades_wakeups
            await shades_wakeups.sweep(self.bot)
        except Exception:  # noqa: BLE001 - an iteration never stops the loop
            logger.exception("Shades wake-up sweep failed")
        if not getattr(self, "_event_index_loaded", False):
            # P2-13: the in-memory index of event subscriptions, built once (one
            # query); retried on the next iteration while the database is down.
            try:
                from services import shades_events
                self._event_index_loaded = await shades_events.load_index(self.bot) is not None
            except Exception:  # noqa: BLE001
                logger.exception("Shades event index load failed")

    @memory_extract_loop.before_loop
    @memory_night_loop.before_loop
    @initiative_loop.before_loop
    @wakeup_loop.before_loop
    async def _before_memory(self):
        wait = getattr(self.bot, "wait_until_ready", None)
        if wait is not None:
            await wait()

    @commands.Cog.listener()
    async def on_raw_member_remove(self, payload):
        """Leaving a server shortens the life of the notes born there (PLAN §9.4)."""
        if not is_available(payload.guild_id):
            return
        from shades.memory import store
        spawn = getattr(self.bot, "spawn", None) or background.spawn
        spawn(store.member_left(self.bot, payload.guild_id, payload.user.id),
              name="shades-memory-left")

    @commands.Cog.listener()
    async def on_member_join(self, member):
        guild_id = getattr(getattr(member, "guild", None), "id", None)
        if guild_id is None or not is_available(guild_id) or getattr(member, "bot", False):
            return
        from shades.memory import store
        spawn = getattr(self.bot, "spawn", None) or background.spawn
        spawn(store.member_returned(self.bot, guild_id, member.id), name="shades-memory-back")

    # ----------------------------------------------------------------- #
    # Audience cache invalidation (PLAN §8.8)
    # ----------------------------------------------------------------- #

    @staticmethod
    def _drop_guild(obj) -> None:
        try:
            guild = getattr(obj, "guild", None)
            if guild is not None:
                confidentiality.audiences.invalidate_guild(guild.id)
        except Exception:  # noqa: BLE001
            logger.debug("audience invalidation failed", exc_info=True)

    @commands.Cog.listener()
    async def on_guild_channel_create(self, channel):
        self._drop_guild(channel)

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel):
        self._drop_guild(channel)

    @commands.Cog.listener()
    async def on_guild_channel_update(self, before, after):
        self._drop_guild(after)

    @commands.Cog.listener()
    async def on_guild_role_create(self, role):
        self._drop_guild(role)

    @commands.Cog.listener()
    async def on_guild_role_delete(self, role):
        self._drop_guild(role)

    @commands.Cog.listener()
    async def on_guild_role_update(self, before, after):
        self._drop_guild(after)

    @commands.Cog.listener()
    async def on_guild_update(self, before, after):
        try:
            confidentiality.audiences.invalidate_guild(after.id)
        except Exception:  # noqa: BLE001
            pass

    @commands.Cog.listener()
    async def on_thread_update(self, before, after):
        confidentiality.audiences.invalidate_channel(after.id)

    @commands.Cog.listener()
    async def on_thread_delete(self, thread):
        confidentiality.audiences.invalidate_channel(thread.id)

    @staticmethod
    def _thread_id(member) -> Optional[int]:
        thread_id = getattr(member, "thread_id", None)
        if thread_id is None:
            thread_id = getattr(getattr(member, "thread", None), "id", None)
        return thread_id

    @commands.Cog.listener()
    async def on_thread_member_join(self, member):
        thread_id = self._thread_id(member)
        if thread_id is not None:
            confidentiality.audiences.invalidate_channel(thread_id)

    @commands.Cog.listener()
    async def on_thread_member_remove(self, member):
        thread_id = self._thread_id(member)
        if thread_id is not None:
            confidentiality.audiences.invalidate_channel(thread_id)


async def setup(bot):
    await bot.add_cog(ShadesListener(bot))
