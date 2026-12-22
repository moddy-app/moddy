"""Economy commands: ``/balance``, ``/daily``, ``/shop`` (and the shared ``/leaderboard``),
the same four under ``/economy``, and ``/economy-staff add | remove | set``.

Discord looks commands up by name: the ``/economy`` twins are what makes them
all come out when someone types "economy". The staff ones have their own group
because Discord hides a whole command or nothing, never one subcommand.

Thin adapters over ``services/economy_actions.py``, published only in servers
where the Economy module is active. Also takes back the temporary roles that
are over.
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from actions.adapters.slash import result_view, run_interaction
from cogs.leaderboard import leaderboard_command
from economy.money import MAX_BALANCE, currency_of
from modules.economy import MODULE_ID
from services.economy_service import settle_interrupted, take_back_expired_roles
from utils.app_emojis import AppEmojis
from utils.components_v2 import create_success_message
from utils.economy_views import build_balance_view, daily_view, draw_balance, shop_view
from utils.i18n import i18n, t
from utils.leaderboard_views import load
from utils.levels_views import member_badge

logger = logging.getLogger("moddy.cogs.economy")

Amount = app_commands.Range[int, 0, MAX_BALANCE]


@app_commands.command(name="balance", description="Show your money, or another member's")
@app_commands.guild_only()
@app_commands.describe(member="The member to look at (you by default)")
async def balance_command(interaction: discord.Interaction,
                          member: Optional[discord.Member] = None):
    await interaction.response.defer(thinking=True)
    locale = i18n.get_user_locale(interaction)
    member = member or interaction.user
    result = await run_interaction(interaction, "economy.show", member_id=member.id)
    if not result.ok:
        await interaction.followup.send(view=result_view(result, locale))
        return
    bot, info = interaction.client, result.native
    currency = await currency_of(bot, info["config"], locale)
    await interaction.followup.send(
        view=build_balance_view(member, info, currency, locale, mine=member == interaction.user,
                                badge=await member_badge(bot, member)),
        file=await draw_balance(bot, member, info, currency, locale))


@app_commands.command(name="daily", description="Take your daily gift")
@app_commands.guild_only()
async def daily_command(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    await interaction.followup.send(view=await daily_view(interaction))


@app_commands.command(name="shop", description="See what you can buy in this server")
@app_commands.guild_only()
async def shop_command(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    await interaction.followup.send(view=await shop_view(interaction),
                                    allowed_mentions=discord.AllowedMentions.none())


economy_group = app_commands.Group(
    name="economy", description="Your money, your daily gift and the shop", guild_only=True)
for _command in (balance_command, daily_command, shop_command):
    economy_group.command(name=_command.name,
                          description=_command.description)(_command.callback)


@economy_group.command(name="leaderboard", description="Show the richest members of the server")
async def economy_leaderboard(interaction: discord.Interaction):
    await interaction.response.defer(thinking=True)
    _, view = await load(interaction, "economy")
    await interaction.followup.send(view=view, allowed_mentions=discord.AllowedMentions.none())


staff_group = app_commands.Group(
    name="economy-staff", description="Change a member's money", guild_only=True,
    default_permissions=discord.Permissions(manage_guild=True))


async def _edit(interaction: discord.Interaction, operation: str, member: discord.Member,
                amount: int):
    await interaction.response.defer(ephemeral=True, thinking=True)
    locale = i18n.get_user_locale(interaction)
    result = await run_interaction(interaction, "economy.edit_balance", member_id=member.id,
                                   operation=operation, amount=amount)
    if result.ok:
        currency = await currency_of(interaction.client, result.native["config"], locale)
        view = create_success_message(
            t("commands.economy.edit.title", locale=locale),
            t("commands.economy.edit.body", locale=locale, member=member.mention,
              before=currency.amount(result.data["before"]),
              after=currency.amount(result.data["after"])))
    else:
        view = result_view(result, locale)
    await interaction.followup.send(view=view, ephemeral=True)


@staff_group.command(name="add", description="Give money to a member")
@app_commands.describe(member="The member to change", amount="How much to give")
async def economy_add(interaction: discord.Interaction, member: discord.Member, amount: Amount):
    await _edit(interaction, "add", member, amount)


@staff_group.command(name="remove", description="Take money from a member")
@app_commands.describe(member="The member to change", amount="How much to take")
async def economy_remove(interaction: discord.Interaction, member: discord.Member,
                         amount: Amount):
    await _edit(interaction, "remove", member, amount)


@staff_group.command(name="set", description="Set the exact balance of a member")
@app_commands.describe(member="The member to change", amount="The new value")
async def economy_set(interaction: discord.Interaction, member: discord.Member, amount: Amount):
    await _edit(interaction, "set", member, amount)


class Economy(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        bot.economy_emojis = AppEmojis(bot, "economy", ("oddie",))

    async def cog_load(self):
        self.purchases_loop.start()

    async def cog_unload(self):
        self.purchases_loop.cancel()

    @tasks.loop(minutes=1)
    async def purchases_loop(self):
        if not self.bot.db:
            return
        for job in (settle_interrupted, take_back_expired_roles):
            try:
                await job(self.bot)
            except Exception:  # noqa: BLE001 - a raised exception stops a loop forever
                logger.warning("Economy: %s failed", job.__name__, exc_info=True)

    @purchases_loop.before_loop
    async def _before_purchases(self):
        await self.bot.wait_until_ready()


async def setup(bot):
    await bot.add_cog(Economy(bot))
    bot.register_module_commands(MODULE_ID, [balance_command, daily_command, shop_command,
                                             leaderboard_command, economy_group,
                                             staff_group])
