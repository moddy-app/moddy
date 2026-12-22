"""Levels commands: ``/level``, ``/leaderboard``, ``/levels add | remove | set``.

Thin adapters over ``services/levels_actions.py``, published only in servers
where the Levels module is active. Also runs the daily inactivity loss.
"""

from __future__ import annotations

import logging
from typing import Literal, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from actions.adapters.slash import result_view, run_interaction
from levels.curve import XP_CEILING
from levels.reactions import LevelUpReactions
from modules.levels import MODULE_ID
from utils.components_v2 import create_success_message
from utils.emojis import format_verification_badge, get_user_verification_badge
from utils.i18n import i18n, t
from utils.levels_views import (
    LeaderboardView, build_level_view, draw_level, level_file, number,
)

logger = logging.getLogger("moddy.cogs.levels")

Unit = Literal["xp", "levels"]
Amount = app_commands.Range[int, 0, XP_CEILING]


@app_commands.command(name="level", description="Show your level, or another member's")
@app_commands.guild_only()
@app_commands.describe(member="The member to look at (you by default)")
async def level_command(interaction: discord.Interaction,
                        member: Optional[discord.Member] = None):
    await interaction.response.defer(thinking=True)
    locale = i18n.get_user_locale(interaction)
    member = member or interaction.user
    result = await run_interaction(interaction, "levels.show", member_id=member.id)
    if not result.ok:
        await interaction.followup.send(view=result_view(result, locale))
        return
    png = await draw_level(interaction.client, member, result.native,
                           result.native["config"], locale)
    await interaction.followup.send(
        view=build_level_view(member, result.native, locale,
                              badge=await _badge(interaction.client, member)),
        file=level_file(png))


async def _badge(bot, member: discord.Member) -> str:
    try:
        row = await bot.db.get_user(member.id) or {}
    except Exception as exc:  # noqa: BLE001 - a badge never costs the card
        logger.debug("No badge for %s: %s", member.id, exc)
        return ""
    badge, _, _ = get_user_verification_badge(
        {"public_flags": member.public_flags.value}, row.get("attributes") or {},
        (row.get("data") or {}).get("verification") or {})
    return format_verification_badge(badge)


@app_commands.command(name="leaderboard", description="Show the most active members of the server")
@app_commands.guild_only()
async def leaderboard_command(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    locale = i18n.get_user_locale(interaction)
    result = await run_interaction(interaction, "levels.leaderboard")
    view = (LeaderboardView(result.native, interaction.user.id, interaction.guild.name, locale)
            if result.ok else result_view(result, locale))
    await interaction.followup.send(view=view, allowed_mentions=discord.AllowedMentions.none())


levels_group = app_commands.Group(
    name="levels", description="Change a member's level or XP", guild_only=True,
    default_permissions=discord.Permissions(manage_guild=True))


async def _edit(interaction: discord.Interaction, operation: str, member: discord.Member,
                amount: int, unit: Unit):
    await interaction.response.defer(ephemeral=True, thinking=True)
    locale = i18n.get_user_locale(interaction)
    result = await run_interaction(interaction, "levels.edit_xp", member_id=member.id,
                                   operation=operation, amount=amount, unit=unit)
    if not result.ok:
        await interaction.followup.send(view=result_view(result, locale), ephemeral=True)
        return
    await interaction.followup.send(view=edited_view(member, result.data, locale), ephemeral=True)


def edited_view(member: discord.Member, data: dict, locale: str):
    return create_success_message(
        t("commands.levels.edit.title", locale=locale),
        t("commands.levels.edit.body", locale=locale, member=member.mention,
          level_before=f"`{data['level_before']}`", level_after=f"`{data['level_after']}`",
          xp_before=f"`{number(data['xp_before'])}`", xp_after=f"`{number(data['xp_after'])}`"))


@levels_group.command(name="add", description="Give XP or levels to a member")
@app_commands.describe(member="The member to change", amount="How much to give",
                       unit="XP points (default) or whole levels")
async def levels_add(interaction: discord.Interaction, member: discord.Member,
                     amount: Amount, unit: Unit = "xp"):
    await _edit(interaction, "add", member, amount, unit)


@levels_group.command(name="remove", description="Take XP or levels from a member")
@app_commands.describe(member="The member to change", amount="How much to take",
                       unit="XP points (default) or whole levels")
async def levels_remove(interaction: discord.Interaction, member: discord.Member,
                        amount: Amount, unit: Unit = "xp"):
    await _edit(interaction, "remove", member, amount, unit)


@levels_group.command(name="set", description="Set the exact XP or level of a member")
@app_commands.describe(member="The member to change", amount="The new value",
                       unit="XP points (default) or whole levels")
async def levels_set(interaction: discord.Interaction, member: discord.Member,
                     amount: Amount, unit: Unit = "xp"):
    await _edit(interaction, "set", member, amount, unit)


class Levels(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        bot.level_up_reactions = LevelUpReactions(bot)

    async def cog_load(self):
        self.decay_loop.start()

    async def cog_unload(self):
        self.decay_loop.cancel()

    @tasks.loop(hours=1)
    async def decay_loop(self):
        """Hourly passes; the database makes sure a member loses once a day."""
        manager = self.bot.module_manager
        if manager is None or not self.bot.db:
            return
        for guild_id in list(manager.active_modules):
            try:
                if self.bot.get_guild(guild_id) is None:
                    continue
                module = await manager.get_module_instance(guild_id, MODULE_ID)
                if module is not None:
                    await module.decay()
            except Exception:  # noqa: BLE001 - one server never stops the loop
                logger.warning("Inactivity loss failed in %s", guild_id, exc_info=True)

    @decay_loop.before_loop
    async def _before_decay(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Levels(bot))
    # Per guild, only where the module is active. When the Economy module
    # exists, /leaderboard will have to be published for either of the two.
    bot.register_module_commands(MODULE_ID, [level_command, leaderboard_command, levels_group])
