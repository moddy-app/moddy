"""
Channel moderation commands — ``/clean`` (more to come: lock, unlock, slowmode).

Guild-only slash commands, gated by Discord permissions where Discord checks
them (the channel), answered with one Components V2 card. The rules live in
``channelmod/``, the Discord walk in ``services/channel_clean_service.py``,
the card in ``utils/clean_views.py``. See docs/features/CHANNEL_MODERATION.md.
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from channelmod.clean import (
    KIND_ATTACHMENTS, KIND_BOTS, KIND_LINKS, MAX_AMOUNT, MIN_AMOUNT, make_request,
)
from services import channel_clean_service as clean_service
from utils.clean_views import NO_MENTIONS, build_result_card
from utils.errors import BotMissingPermissions, MissingPermissions, ModdyError
from utils.guild_language import guild_locale
from utils.i18n import get_locale, t

logger = logging.getLogger("moddy.channel_moderation")

#: What Moddy needs IN THE CHANNEL to clean it (Discord checks them there, so a
#: permission granted only on that channel is enough — DISCORD_PERMISSIONS.md).
BOT_CLEAN_PERMISSIONS = ("manage_messages", "read_message_history")


def bot_missing_for_clean(app_permissions: Optional[discord.Permissions]) -> list:
    """Permissions Moddy lacks in the channel (all at once).

    Without ``view_channel`` nothing else holds (implicit deny), so it is the
    only one reported then — granting it is what fixes the rest.
    """
    if app_permissions is None:
        return ["view_channel"]
    if not app_permissions.view_channel:
        return ["view_channel"]
    return [key for key in BOT_CLEAN_PERMISSIONS if not getattr(app_permissions, key, False)]


class ChannelModeration(commands.Cog):
    """Guild-only channel moderation slash commands: /clean."""

    def __init__(self, bot):
        self.bot = bot

    @app_commands.command(
        name="clean",
        description="Delete the latest messages of this channel (1 to 1000).",
    )
    @app_commands.guild_only()
    @app_commands.default_permissions(manage_messages=True)
    @app_commands.describe(
        amount="How many messages to delete (1 to 1000)",
        member="Only delete the messages of this member",
        filter="Only delete bots' messages, messages with links or with attachments",
    )
    @app_commands.choices(filter=[
        app_commands.Choice(name="Bots", value=KIND_BOTS),
        app_commands.Choice(name="Links", value=KIND_LINKS),
        app_commands.Choice(name="Attachments", value=KIND_ATTACHMENTS),
    ])
    async def clean(
        self,
        interaction: discord.Interaction,
        amount: app_commands.Range[int, MIN_AMOUNT, MAX_AMOUNT],
        member: Optional[discord.User] = None,
        filter: Optional[app_commands.Choice[str]] = None,
    ):
        locale = get_locale(interaction)
        channel = interaction.channel

        if not clean_service.is_cleanable(channel):
            raise ModdyError(
                title=t("commands.clean.errors.unsupported_title", locale=locale),
                description=t("commands.clean.errors.unsupported", locale=locale),
                severity="warning",
            )

        # "Manage Messages" in THIS channel: Discord computes it for the
        # interaction (roles + overwrites), the command's default permission is
        # only a hint server admins can override.
        if not interaction.permissions.manage_messages:
            raise MissingPermissions(["manage_messages"])

        missing = bot_missing_for_clean(interaction.app_permissions)
        if missing:
            raise BotMissingPermissions(missing)

        if not clean_service.try_acquire(channel.id):
            raise ModdyError(
                title=t("commands.clean.errors.busy_title", locale=locale),
                description=t("commands.clean.errors.busy", locale=locale),
                severity="warning",
            )

        try:
            await interaction.response.defer(ephemeral=True, thinking=True)

            guild_lang = await guild_locale(self.bot, interaction.guild)
            reason = t(
                "commands.clean.audit_reason", locale=guild_lang,
                moderator=interaction.user.name, id=interaction.user.id,
            )
            request = make_request(
                amount,
                member_id=member.id if member else None,
                kind=filter.value if filter else None,
            )

            try:
                result = await clean_service.run(channel, request, reason=reason)
            except discord.Forbidden:
                # The pre-check passed but Discord still said no (a race, or
                # history hidden by an overwrite changed meanwhile).
                raise BotMissingPermissions(list(BOT_CLEAN_PERMISSIONS))

            logger.info(
                "[clean] guild=%s channel=%s moderator=%s requested=%s deleted=%s "
                "old=%s pinned=%s scanned=%s failed=%s",
                interaction.guild_id, channel.id, interaction.user.id, request.amount,
                result.deleted, result.skipped_old, result.kept_pinned, result.scanned,
                result.failed,
            )
            await interaction.followup.send(
                view=build_result_card(result, channel_id=channel.id, locale=locale),
                ephemeral=True,
                allowed_mentions=NO_MENTIONS,
            )
        finally:
            clean_service.release(channel.id)


async def setup(bot):
    await bot.add_cog(ChannelModeration(bot))
