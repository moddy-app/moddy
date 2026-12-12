"""``/shades block|unblock|memory`` — blocks (PLAN §8.7 a) and the member's memory (§9.4).

Published only where the ``shades`` module is enabled
(:meth:`ModdyBot.register_module_commands`), and answering "unavailable"
outside the test servers (``shades.is_available``). Who may use it: the
member needs the config's ``block_permission`` (default
``moderate_members``) for block / unblock, checked here on every call.
``/shades memory`` is for every member (what the shades remember about
them, P2-06), so the group carries no ``default_permissions`` any more:
block / unblock were always checked in code, never by Discord.

A server can never lift a block posed by the Moddy team (``shades/blocks.py``).
Every block / unblock goes to the server logs (category ``shades``).
Responses are Components V2 cards, ephemeral, in the member's language.
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands

from shades import blocks, is_available
from shades.config import DEFAULT_BLOCK_PERMISSION
from utils.components_v2 import create_error_message, create_success_message
from utils.i18n import t

logger = logging.getLogger("moddy.cogs.shades_commands")

MODULE_ID = "shades"
#: Longest block a server can pose with a duration (longer → permanent).
MAX_BLOCK_S = 365 * 86400

shades_group = app_commands.Group(
    name="shades",
    description="Moddy on this server: who it answers, what it remembers about you",
    guild_only=True,
)


def _locale(interaction: discord.Interaction) -> str:
    return str(interaction.locale) if interaction.locale else "en-US"


async def _settings(bot, guild_id: int):
    from modules.shades import get_settings

    return await get_settings(bot, guild_id)


def may_block(member, permission: str) -> bool:
    perms = getattr(member, "guild_permissions", None)
    return bool(perms is not None and (perms.administrator or getattr(perms, permission, False)))


async def _guard(interaction: discord.Interaction):
    """Settings when the caller may manage blocks here, else answers and returns None."""
    locale = _locale(interaction)
    guild = interaction.guild
    if guild is None or not is_available(guild.id):
        await interaction.response.send_message(view=create_error_message(
            t("shades.commands.unavailable.title", locale=locale),
            t("shades.commands.unavailable.text", locale=locale)), ephemeral=True)
        return None
    settings = await _settings(interaction.client, guild.id)
    permission = getattr(settings, "block_permission", None) or DEFAULT_BLOCK_PERMISSION
    if settings is None:
        await interaction.response.send_message(view=create_error_message(
            t("shades.commands.unavailable.title", locale=locale),
            t("shades.commands.inactive", locale=locale)), ephemeral=True)
        return None
    if not may_block(interaction.user, permission):
        await interaction.response.send_message(view=create_error_message(
            t("shades.commands.forbidden.title", locale=locale),
            t("shades.commands.forbidden.text", locale=locale,
              permission=t(f"modules.logs.permissions.{permission}", locale=locale))),
            ephemeral=True)
        return None
    return settings


def parse_block_duration(text: Optional[str]):
    """Seconds, None for permanent, or False when unreadable / out of range."""
    if not text or not text.strip():
        return None
    from automod.actions import parse_duration

    seconds = parse_duration(text)
    if not seconds or seconds < 60 or seconds > MAX_BLOCK_S:
        return False
    return seconds


async def do_block(bot, guild, moderator, member, *, duration_s: Optional[int],
                   reason: Optional[str]) -> blocks.BlockResult:
    result = await blocks.block(bot, user_id=member.id, guild_id=guild.id, source="guild",
                                reason=reason, author_id=moderator.id, duration_s=duration_s)
    if result.ok:
        from serverlogs.listeners.shades import log_block_event

        await log_block_event(bot, guild, blocked=True, user=member, moderator=moderator,
                              reason=reason, expires_at=result.expires_at)
    return result


async def do_unblock(bot, guild, moderator, *, user_id: int,
                     user: Optional[discord.abc.User] = None) -> blocks.UnblockResult:
    result = await blocks.unblock(bot, user_id=user_id, guild_id=guild.id,
                                  lifted_by=moderator.id)
    if result.lifted:
        from serverlogs.listeners.shades import log_block_event

        await log_block_event(bot, guild, blocked=False, user=user, user_id=user_id,
                              moderator=moderator)
    return result


@shades_group.command(name="block", description="Stop Moddy from answering a member here")
@app_commands.describe(member="The member Moddy should stop answering",
                       duration="How long, e.g. 2h, 3d (empty = until unblocked)",
                       reason="Why (shown in the server logs)")
async def shades_block(interaction: discord.Interaction, member: discord.Member,
                       duration: Optional[str] = None, reason: Optional[str] = None):
    locale = _locale(interaction)
    if await _guard(interaction) is None:
        return
    if member.bot:
        await interaction.response.send_message(view=create_error_message(
            t("shades.commands.block.error_title", locale=locale),
            t("shades.commands.block.is_bot", locale=locale)), ephemeral=True)
        return
    seconds = parse_block_duration(duration)
    if seconds is False:
        await interaction.response.send_message(view=create_error_message(
            t("shades.commands.block.error_title", locale=locale),
            t("shades.commands.block.bad_duration", locale=locale)), ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    result = await do_block(interaction.client, interaction.guild, interaction.user, member,
                            duration_s=seconds, reason=(reason or "").strip()[:500] or None)
    if not result.ok:
        await interaction.followup.send(view=create_error_message(
            t("shades.commands.block.error_title", locale=locale),
            t("shades.commands.failed", locale=locale)), ephemeral=True)
        return
    if seconds:
        from automod.actions import format_duration

        text = t("shades.commands.block.done_for", locale=locale, user=member.mention,
                 duration=format_duration(seconds, locale))
    else:
        text = t("shades.commands.block.done_permanent", locale=locale, user=member.mention)
    await interaction.followup.send(view=create_success_message(
        t("shades.commands.block.title", locale=locale), text), ephemeral=True)


@shades_group.command(name="unblock", description="Let Moddy answer a member here again")
@app_commands.describe(member="The member Moddy may answer again")
async def shades_unblock(interaction: discord.Interaction, member: discord.User):
    locale = _locale(interaction)
    if await _guard(interaction) is None:
        return
    await interaction.response.defer(ephemeral=True)
    result = await do_unblock(interaction.client, interaction.guild, interaction.user,
                              user_id=member.id, user=member)
    if result.error:
        view = create_error_message(t("shades.commands.unblock.error_title", locale=locale),
                                    t("shades.commands.failed", locale=locale))
    elif result.lifted:
        text = t("shades.commands.unblock.done", locale=locale, user=member.mention)
        if result.team_block_remains:
            text += "\n" + t("shades.commands.unblock.team_remains", locale=locale)
        view = create_success_message(t("shades.commands.unblock.title", locale=locale), text)
    elif result.team_block_remains:
        view = create_error_message(t("shades.commands.unblock.error_title", locale=locale),
                                    t("shades.commands.unblock.team_only", locale=locale))
    else:
        view = create_error_message(t("shades.commands.unblock.error_title", locale=locale),
                                    t("shades.commands.unblock.not_blocked", locale=locale,
                                      user=member.mention))
    await interaction.followup.send(view=view, ephemeral=True)


@shades_group.command(name="memory", description="See, delete or export what Moddy remembers about you")
async def shades_memory(interaction: discord.Interaction):
    from utils.i18n import i18n
    from utils.shades_memory_views import MemoryView

    locale = i18n.get_user_locale(interaction)
    guild = interaction.guild
    if guild is None or not is_available(guild.id):
        await interaction.response.send_message(view=create_error_message(
            t("shades.commands.unavailable.title", locale=locale),
            t("shades.commands.unavailable.text", locale=locale)), ephemeral=True)
        return
    await interaction.response.defer(ephemeral=True)
    view = await MemoryView.build(interaction.client, interaction.user.id, locale,
                                  guild_id=guild.id)
    await interaction.followup.send(view=view, ephemeral=True)


class ShadesCommands(commands.Cog):
    """Holder cog: the group lives at module level (module-gated publication)."""

    def __init__(self, bot):
        self.bot = bot


async def setup(bot):
    await bot.add_cog(ShadesCommands(bot))
    register = getattr(bot, "register_module_commands", None)
    if register is not None:
        register(MODULE_ID, [shades_group])
