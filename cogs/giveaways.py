"""``/giveaway``, the draw sweeper and the count of messages sent.

The commands are published only in servers where the Giveaways module is
active; a giveaway already posted goes on to its draw either way.
See docs/features/GIVEAWAYS.md.
"""

from __future__ import annotations

import logging
from typing import List, Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from actions.adapters.slash import result_view, run_from_interaction, run_interaction
from core.giveaways import rules as core
from modules.giveaways import MODULE_ID
from moddy.app_commands import Duration
from services.giveaway_service import KEEP_DAYS, GiveawayService
from utils.giveaway_views import list_view
from utils.i18n import i18n

logger = logging.getLogger("moddy.cogs.giveaways")

HELP_CATEGORY = "community"

#: One purge of the old giveaways every this many sweeps (15 s each): once a day.
_PURGE_EVERY = 5760

giveaway_group = app_commands.Group(
    name="giveaway", description="Prizes drawn among the members who enter",
    guild_only=True)


@giveaway_group.command(name="create", description="Start a giveaway")
@app_commands.describe(
    prize="What to win", duration="How long, e.g. 30m, 2h or 3d",
    winners="How many winners", channel="Where to post it (this channel by default)",
    required_role="Role needed to enter", required_role_2="Second role needed",
    any_role="One of the two roles is enough", forbidden_role="Role that cannot enter",
    bonus_role="Role with more chances", bonus_chances="Chances of the bonus role",
    messages="Messages to send after the start before entering",
    counted="Numbers to have counted in the counting channel",
    account_days="Minimum age of the Discord account, in days",
    member_days="Minimum days on the server", max_entries="Entries accepted at most")
async def giveaway_create(
        interaction: discord.Interaction,
        prize: app_commands.Range[str, 1, core.MAX_PRIZE],
        duration: Duration,
        winners: app_commands.Range[int, 1, core.MAX_WINNERS] = 1,
        channel: Optional[discord.TextChannel] = None,
        required_role: Optional[discord.Role] = None,
        required_role_2: Optional[discord.Role] = None,
        any_role: bool = False,
        forbidden_role: Optional[discord.Role] = None,
        bonus_role: Optional[discord.Role] = None,
        bonus_chances: app_commands.Range[int, 2, core.MAX_BONUS_CHANCES] = 2,
        messages: Optional[app_commands.Range[int, 1, core.MAX_MESSAGES]] = None,
        counted: Optional[app_commands.Range[int, 1, core.MAX_COUNTED]] = None,
        account_days: Optional[app_commands.Range[int, 1, core.MAX_AGE_DAYS]] = None,
        member_days: Optional[app_commands.Range[int, 1, core.MAX_AGE_DAYS]] = None,
        max_entries: Optional[app_commands.Range[int, 1, core.MAX_ENTRIES]] = None):
    await run_from_interaction(
        interaction, "giveaways.create",
        channel_id=channel.id if channel else interaction.channel_id,
        prize=prize, duration=duration, winners=winners,
        required_role_id=getattr(required_role, "id", None),
        required_role_2_id=getattr(required_role_2, "id", None), any_role=any_role,
        forbidden_role_id=getattr(forbidden_role, "id", None),
        bonus_role_id=getattr(bonus_role, "id", None), bonus_chances=bonus_chances,
        messages=messages, counted=counted, account_days=account_days, member_days=member_days,
        max_entries=max_entries)


async def _suggest(interaction: discord.Interaction, current: str, *, ended: bool
                   ) -> List[app_commands.Choice[int]]:
    db = getattr(interaction.client, "db", None)
    if db is None or interaction.guild_id is None:
        return []
    repo = db.giveaways
    rows = await (repo.recent_ended(interaction.guild_id) if ended
                  else repo.running(interaction.guild_id))
    needle = str(current or "").casefold().lstrip("#")
    return [app_commands.Choice(name=f"#{r['id']} · {r['prize']}"[:100], value=r["id"])
            for r in rows
            if needle in str(r["id"]) or needle in r["prize"].casefold()][:25]


async def _running(interaction: discord.Interaction, current: str):
    return await _suggest(interaction, current, ended=False)


async def _ended(interaction: discord.Interaction, current: str):
    return await _suggest(interaction, current, ended=True)


@giveaway_group.command(name="end", description="Draw a giveaway now")
@app_commands.describe(giveaway="The giveaway, or its number")
@app_commands.autocomplete(giveaway=_running)
async def giveaway_end(interaction: discord.Interaction, giveaway: int):
    await run_from_interaction(interaction, "giveaways.end", giveaway_id=giveaway)


@giveaway_group.command(name="reroll", description="Draw new winners of an ended giveaway")
@app_commands.describe(giveaway="The giveaway, or its number",
                       winners="How many new winners")
@app_commands.autocomplete(giveaway=_ended)
async def giveaway_reroll(interaction: discord.Interaction, giveaway: int,
                          winners: app_commands.Range[int, 1, core.MAX_WINNERS] = 1):
    await run_from_interaction(interaction, "giveaways.reroll", giveaway_id=giveaway,
                               winners=winners)


@giveaway_group.command(name="pause", description="Close the entries for now")
@app_commands.describe(giveaway="The giveaway, or its number")
@app_commands.autocomplete(giveaway=_running)
async def giveaway_pause(interaction: discord.Interaction, giveaway: int):
    await run_from_interaction(interaction, "giveaways.pause", giveaway_id=giveaway)


@giveaway_group.command(name="resume", description="Open a paused giveaway again")
@app_commands.describe(giveaway="The giveaway, or its number")
@app_commands.autocomplete(giveaway=_running)
async def giveaway_resume(interaction: discord.Interaction, giveaway: int):
    await run_from_interaction(interaction, "giveaways.resume", giveaway_id=giveaway)


@giveaway_group.command(name="delete", description="Delete a giveaway and its message")
@app_commands.describe(giveaway="The giveaway, or its number")
@app_commands.autocomplete(giveaway=_running)
async def giveaway_delete(interaction: discord.Interaction, giveaway: int):
    await run_from_interaction(interaction, "giveaways.delete", giveaway_id=giveaway)


@giveaway_group.command(name="list", description="Giveaways running on this server")
async def giveaway_list(interaction: discord.Interaction):
    await interaction.response.defer(ephemeral=True, thinking=True)
    locale = i18n.get_user_locale(interaction)
    result = await run_interaction(interaction, "giveaways.list")
    view = list_view(locale, result.native) if result.ok else result_view(result, locale)
    await interaction.followup.send(view=view, ephemeral=True,
                                    allowed_mentions=discord.AllowedMentions.none())


class Giveaways(commands.Cog):
    def __init__(self, bot):
        self.bot = bot
        if getattr(bot, "giveaways", None) is None:
            bot.giveaways = GiveawayService(bot)
        self._sweeps = 0

    async def cog_load(self):
        self.sweeper.start()

    async def cog_unload(self):
        self.sweeper.cancel()

    @tasks.loop(seconds=15)
    async def sweeper(self):
        if self.bot.db is None:
            return
        try:
            await self.bot.giveaways.flush()
            await self.bot.giveaways.sweep()
            self._sweeps += 1
            if self._sweeps % _PURGE_EVERY == 1:
                await self.bot.db.giveaways.purge(KEEP_DAYS)
        except Exception as e:  # noqa: BLE001 - the loop must survive
            logger.warning(f"[Giveaways] Sweep failed: {e}", exc_info=True)

    @sweeper.before_loop
    async def before_sweeper(self):
        await self.bot.wait_until_ready()
        if self.bot.db is None:
            return
        try:
            await self.bot.giveaways.load_tracked()
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Giveaways] Could not load the message counts: {e}",
                           exc_info=True)

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        guild = message.guild
        if guild is None or message.author.bot \
                or guild.id not in self.bot.giveaways.tracked:
            return
        try:
            if await self.bot.text_commands.is_command(message):
                return
            self.bot.giveaways.note_message(guild.id, message.author.id)
        except Exception:  # noqa: BLE001
            logger.warning("Giveaway message count failed in %s", guild.id, exc_info=True)


async def setup(bot):
    await bot.add_cog(Giveaways(bot))
    bot.register_module_commands(MODULE_ID, [giveaway_group])
