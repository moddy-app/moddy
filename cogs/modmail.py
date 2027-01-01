"""
Modmail cog — the gateway events the relay needs, and nothing else.

A modmail is a ticket: its commands are the ``/ticket`` ones (cogs/tickets.py),
its logic is ``services/modmail_service.py``.

Raw events for edits and deletions: a conversation lasts days, the message
cache minutes.
"""

from __future__ import annotations

import logging

import discord
from discord.ext import commands

from config import DEV_ALLOWED_IDS, IS_DEV
from utils import staff_permissions as _perms

logger = logging.getLogger('moddy.cogs.modmail')


class Modmail(commands.Cog):
    """Feeds DMs, modmail channels and the team's Brocoli threads to their service."""

    def __init__(self, bot):
        self.bot = bot

    def _ignored(self, message: discord.Message) -> bool:
        """Bots, webhooks, staff commands, and everyone but the team while
        Moddy is in development or in maintenance (as in ``bot.on_message``)."""
        author = message.author
        if author.bot or message.webhook_id:
            return True
        if getattr(self.bot, 'maintenance_mode', False) and not self.bot.is_developer(author.id):
            return True
        if IS_DEV and not self.bot.is_developer(author.id) and author.id not in DEV_ALLOWED_IDS:
            return True
        manager = _perms.staff_permissions
        return bool(manager and manager.parse_staff_command(message.content or ""))

    async def _is_command(self, message: discord.Message) -> bool:
        """A typed command (``!ticket close``) is for Moddy, not for the other side."""
        try:
            return await self.bot.text_commands.is_command(message)
        except Exception:  # noqa: BLE001 - in doubt, what looks like one is not sent
            logger.warning("Could not tell whether %s is a command", message.id, exc_info=True)
            prefixes = await self.bot.get_prefix(message)
            return (message.content or "").startswith(tuple(prefixes))

    def _is_brocoli_thread(self, channel_id: int) -> bool:
        brocoli = getattr(self.bot, 'brocoli_dm', None)
        return brocoli is not None and brocoli.enabled and brocoli.threads.is_thread(channel_id)

    def _relayed(self, channel_id: int) -> bool:
        return self.bot.tickets.is_open_ticket_channel(channel_id) \
            or self._is_brocoli_thread(channel_id)

    @property
    def service(self):
        return self.bot.modmail if getattr(self.bot, 'db', None) else None

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        if message.type is discord.MessageType.thread_created:
            brocoli = getattr(self.bot, 'brocoli_dm', None)
            if brocoli is not None:
                await brocoli.threads.hide_notice(message)
            return
        service = self.service
        if service is None or message.author.bot:
            return
        if message.guild is None:
            if isinstance(message.channel, discord.DMChannel) and not self._ignored(message) \
                    and not await self._is_command(message):
                # One dispatcher for both, so a DM never reaches Brocoli and a team.
                brocoli = getattr(self.bot, 'brocoli_dm', None)
                if brocoli is None or not await brocoli.on_message(message):
                    await service.on_member_message(message)
        elif self._is_brocoli_thread(message.channel.id):
            if not self._ignored(message) and not await self._is_command(message):
                await self.bot.brocoli_dm.on_team_message(message)
        elif isinstance(message.channel, discord.TextChannel) \
                and self.bot.tickets.is_open_ticket_channel(message.channel.id) \
                and not self._ignored(message) and not await self._is_command(message):
            await service.on_staff_message(message)

    @commands.Cog.listener()
    async def on_raw_message_edit(self, payload: discord.RawMessageUpdateEvent):
        service = self.service
        message = payload.message
        # No edition date: Discord only added a link preview.
        if service is None or message.edited_at is None \
                or message.author.bot or message.webhook_id:
            return
        if payload.guild_id is None:
            await service.on_member_edit(message)
        elif self._relayed(payload.channel_id):
            await service.on_staff_edit(message)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent):
        service = self.service
        if service is None:
            return
        if payload.guild_id is None:
            cached = payload.cached_message
            if cached is not None and cached.author.bot:
                return
            await service.on_member_delete(
                payload.message_id, cached.author.id if cached is not None else None)
        elif self._relayed(payload.channel_id):
            await service.on_staff_delete(payload.channel_id, [payload.message_id])

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent):
        service = self.service
        if service is not None and self._relayed(payload.channel_id):
            await service.on_staff_delete(payload.channel_id, sorted(payload.message_ids))

    @commands.Cog.listener()
    async def on_member_join(self, member: discord.Member):
        if self.service is not None and not member.bot:
            self.service.forget_servers(member.id)


async def setup(bot):
    await bot.add_cog(Modmail(bot))
