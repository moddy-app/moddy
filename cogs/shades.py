"""Shades listener: perception and wake-up (PLAN §4.1 ter, §4.6, §8.4).

Every guild message goes through :meth:`ShadesListener.on_message`. The
filters run **cheapest first** and the hot path makes **no SQL query**: the
module state and config come from the module manager's memory
(``modules.shades.cached_settings``), the opt-out / block / suspension checks
read Redis caches (``shades/blocks.py``; opt-out: P1-07).

Order (each step exits early):

1. Shades unavailable here (switch, test servers), a DM.
2. Module not active / simulation in this guild (cache only; a cold cache is
   warmed in the background and this message is missed).
3. Author is a bot or a webhook (including Moddy itself).
4. :func:`staff.framework.routing.claims_message` does not give it to the shade.
5. Channel ignored or blind (thread → parent), or a Brocoli channel.
6. Channel type not perceived (categories, DMs, …).
7. Author opted out → nothing stored, nothing answered.
8. Perceive + push to the channel ring buffer (Redis).
9. Author blocked or guild suspended → stored, never woken.
10. Wake detection → ``services.shades_service.on_wake`` in the background;
    any other stored message → ``shades_service.on_message`` (conversation
    attachment, attention — P1-04).

Any exception is caught and logged: a failure here never reaches another
listener or another guild.
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord.ext import commands

from shades import is_available
from shades import blocks, perception, privacy, wake
from shades.builtin import MODDY

logger = logging.getLogger("moddy.cogs.shades")


def _brocoli_channel(channel_id: int) -> bool:
    try:
        from cogs.brocoli_chat import is_known_brocoli_channel
    except Exception:  # noqa: BLE001 - Brocoli not loadable: nothing to skip
        return False
    return is_known_brocoli_channel(channel_id)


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

    async def cog_unload(self):
        gateway = getattr(self.bot, "gateway", None)
        if gateway is not None and hasattr(gateway, "set_ai_suspension_check"):
            gateway.set_ai_suspension_check(None)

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
            await self.handle_message(message)
        except Exception:  # noqa: BLE001 - never leak into other listeners
            logger.exception("Shades listener failed on message %s",
                             getattr(message, "id", "?"))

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

        from services import shades_service
        signal = wake.detect(perceived, MODDY.wake_names(), bot_id)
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


async def setup(bot):
    await bot.add_cog(ShadesListener(bot))
