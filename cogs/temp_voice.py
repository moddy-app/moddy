"""
Temporary voice channels — the Discord wiring.

A ``modules/*.py`` is instantiated *per guild* and so cannot own a listener or
a loop; this cog does, and hands everything else to ``bot.temp_voice``
(``services/temp_voice_service.py``).

**The listeners.** ``on_voice_state_update`` runs for every join and leave of
every server, so the service answers its first question (is this one of our
channels?) from an in-memory set and touches the database only for the ones
that are.

**The sweeper.** A temporary channel that empties is a row with ``empty_since``
set — never a timer — so a restart loses no deletion: whatever came due while
the bot was down is simply due when it comes back. The same first run also
*reconciles* every row with what Discord says now (a channel deleted by hand,
an owner who left, a room that filled or emptied in the meantime).

See docs/features/TEMP_VOICE.md.
"""

import logging

import discord
from discord.ext import commands, tasks

from services.temp_voice_service import SWEEP_SECONDS

logger = logging.getLogger("moddy.cogs.temp_voice")


class TempVoice(commands.Cog):
    """Voice events, the empty-channel sweeper and the boot recovery."""

    def __init__(self, bot):
        self.bot = bot

    @property
    def service(self):
        return getattr(self.bot, "temp_voice", None)

    async def cog_load(self):
        self.sweep.start()

    async def cog_unload(self):
        self.sweep.cancel()

    # ---------------------------------------------------------------- events

    @commands.Cog.listener()
    async def on_voice_state_update(self, member: discord.Member,
                                    before: discord.VoiceState, after: discord.VoiceState):
        service = self.service
        if service is None:
            return
        try:
            await service.on_voice_state(member, before, after)
        except Exception:  # noqa: BLE001 - one member's move never breaks the listener
            logger.exception("Temp voice failed handling a voice update in guild %s",
                             getattr(member.guild, "id", "?"))

    @commands.Cog.listener()
    async def on_guild_channel_delete(self, channel: discord.abc.GuildChannel):
        service = self.service
        if service is None or not isinstance(channel, discord.VoiceChannel):
            return
        if not (service.is_temp(channel.id) or service.is_waiting(channel.id)):
            return
        try:
            await service.on_channel_delete(channel)
        except Exception:  # noqa: BLE001
            logger.exception("Temp voice failed handling the deletion of %s", channel.id)

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        """Moddy left: its channels are gone from our point of view."""
        service = self.service
        if service is None or not self.bot.db:
            return
        try:
            await self.bot.db.tv_delete_guild_channels(guild.id)
            service.forget_guild(guild.id)
        except Exception:  # noqa: BLE001
            logger.exception("Temp voice could not clean up guild %s", guild.id)

    # --------------------------------------------------------------- sweeper

    @tasks.loop(seconds=SWEEP_SECONDS)
    async def sweep(self):
        service = self.service
        if service is None or not self.bot.db or not self.bot.db.pool:
            return
        try:
            await service.sweep()
        except Exception:  # noqa: BLE001 - a raised exception would stop the loop forever
            logger.exception("Temp voice sweep failed")

    @sweep.before_loop
    async def before_sweep(self):
        await self.bot.wait_until_ready()
        service = self.service
        if service is None or not self.bot.db or not self.bot.db.pool:
            return
        try:
            await service.hydrate()
            await service.reconcile()
        except Exception:  # noqa: BLE001 - recovery is best effort; the sweeper still runs
            logger.exception("Temp voice boot recovery failed")


async def setup(bot):
    await bot.add_cog(TempVoice(bot))
