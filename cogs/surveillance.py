"""``/surveillance`` (module-gated), the watched members' messages and
reactions, and the sweeper (end of duration, purge).

The other events a surveillance relays come from the server logs
(``core/serverlogs/``). See docs/features/SURVEILLANCE.md.
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from actions.adapters.slash import run_from_interaction
from core.serverlogs.renderer import LogEntry, escape, fmt_channel, fmt_user
from core.surveillance import config as core
from core.surveillance import events
from moddy.app_commands import Duration, answer_on_click
from services.surveillance_service import SurveillanceService
from utils.errors import InvalidInput, NotAllowed, ModuleDisabled
from utils.guild_language import guild_locale
from utils.i18n import i18n, t
from utils.surveillance_views import SetupView, list_card, options_for

HELP_CATEGORY = "moderation"
MODULE_ID = "surveillance"

logger = logging.getLogger("moddy.cogs.surveillance")

surveillance_group = app_commands.Group(
    name="surveillance", description="Watch a member for a limited time", guild_only=True)


async def _module(interaction: discord.Interaction):
    """The module of this server, for someone allowed to use it (raises otherwise)."""
    manager = interaction.client.module_manager
    module = await manager.get_module_instance(interaction.guild_id, MODULE_ID)
    if module is None or not module.enabled:
        raise ModuleDisabled()
    if not module.can_manage(interaction.user):
        raise NotAllowed(description=t("modules.surveillance.errors.staff_only",
                                       locale=i18n.get_user_locale(interaction)))
    return module


@surveillance_group.command(name="open", description="Start watching a member")
@app_commands.describe(member="The member to watch", reason="Why",
                       duration="How long, e.g. 7d or 2w")
async def surveillance_open(interaction: discord.Interaction, member: discord.Member,
                            reason: app_commands.Range[str, 3, core.REASON_MAX],
                            duration: Optional[Duration] = None):
    module = await _module(interaction)
    locale = i18n.get_user_locale(interaction)
    bot = interaction.client

    def invalid(key: str, **values):
        return InvalidInput(description=t(f"modules.surveillance.errors.{key}",
                                          locale=locale, **values))

    if member.bot:
        raise invalid("bot")
    if member.id == interaction.user.id:
        raise invalid("self")
    if not module.outranks(interaction.user, member):
        raise invalid("hierarchy")
    maximum = module.settings["max_duration_days"]
    try:
        days = core.parse_days(duration) or maximum
    except ValueError:
        raise invalid("duration", max=maximum)
    if days > maximum:
        raise invalid("duration", max=maximum)
    if await answer_on_click(interaction):
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    await bot.surveillance.ensure_loaded()
    if bot.surveillance.running(interaction.guild_id, member.id):
        raise invalid("already_watched")
    draft = await bot.db.create_surveillance_draft(
        guild_id=interaction.guild_id, target_id=member.id, opened_by=interaction.user.id,
        reason=reason, duration_days=days)
    row = await bot.db.get_surveillance(draft)
    options = await options_for(bot, interaction.guild, row)
    if not options["modes"]:
        raise invalid("nothing_usable")
    await bot.db.update_surveillance_draft(
        draft, mode=options["mode"], ping=options["ping"], actions=options["actions"])
    await interaction.followup.send(view=SetupView(row, options, locale), ephemeral=True)


async def _change(interaction: discord.Interaction, verb: str, member: discord.User):
    await run_from_interaction(interaction, f"surveillance.{verb}", user_id=member.id)


@surveillance_group.command(name="pause", description="Pause the surveillance of a member")
@app_commands.describe(member="The watched member")
async def surveillance_pause(interaction: discord.Interaction, member: discord.User):
    await _change(interaction, "pause", member)


@surveillance_group.command(name="resume", description="Resume the surveillance of a member")
@app_commands.describe(member="The watched member")
async def surveillance_resume(interaction: discord.Interaction, member: discord.User):
    await _change(interaction, "resume", member)


@surveillance_group.command(name="end", description="End the surveillance of a member")
@app_commands.describe(member="The watched member")
async def surveillance_end(interaction: discord.Interaction, member: discord.User):
    await _change(interaction, "end", member)


@surveillance_group.command(name="list", description="Members currently watched")
async def surveillance_list(interaction: discord.Interaction):
    await _module(interaction)
    await interaction.response.defer(ephemeral=True, thinking=True)
    rows = await interaction.client.db.list_surveillances(interaction.guild_id)
    await interaction.followup.send(
        view=list_card(rows, i18n.get_user_locale(interaction)), ephemeral=True,
        allowed_mentions=discord.AllowedMentions.none())


class Surveillance(commands.Cog):

    def __init__(self, bot):
        self.bot = bot
        if getattr(bot, "surveillance", None) is None:
            bot.surveillance = SurveillanceService(bot)

    async def cog_load(self):
        self.sweeper.start()

    async def cog_unload(self):
        self.sweeper.cancel()

    @tasks.loop(minutes=1)
    async def sweeper(self):
        try:
            await self.bot.surveillance.sweep()
        except Exception as e:  # noqa: BLE001 - the loop must survive
            logger.warning(f"[Surveillance] Sweep failed: {e}", exc_info=True)

    @sweeper.before_loop
    async def before_sweeper(self):
        await self.bot.wait_until_ready()

    # ------------------------------------------------------------------ #
    # What the server logs never say: messages and reactions
    # ------------------------------------------------------------------ #

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message):
        guild = message.guild
        service = self.bot.surveillance
        if guild is None or service.watched(guild.id, message.author.id) is None:
            return
        try:
            if service.is_surveillance_channel(guild.id, message.channel):
                return
            service.remember_author(message.id, message.author.id)
            entry = await self._entry(guild, events.MESSAGE_SEND, message.author)
            entry.kind = "create"
            entry.line("channel", fmt_channel(message.channel))
            entry.line("message_id", f"`{message.id}`")
            entry.url(message.jump_url)
            if message.content:
                entry.block("message", message.content, filename=f"message-{message.id}.txt")
            if message.attachments:
                entry.block("attachments", "\n".join(
                    f"[{escape(a.filename)}]({a.url})" for a in message.attachments)[:1000])
            await self._relay(guild, entry)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Surveillance] Could not relay a message: {e}", exc_info=True)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent):
        await self._reaction(payload, events.REACTION_ADD)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent):
        await self._reaction(payload, events.REACTION_REMOVE)

    async def _reaction(self, payload, event: str):
        service = self.bot.surveillance
        if payload.guild_id is None or service.watched(payload.guild_id, payload.user_id) is None:
            return
        guild = self.bot.get_guild(payload.guild_id)
        if guild is None:
            return
        try:
            channel = guild.get_channel_or_thread(payload.channel_id)
            if service.is_surveillance_channel(guild.id, channel):
                return
            member = payload.member or guild.get_member(payload.user_id)
            entry = await self._entry(guild, event, member)
            entry.kind = "create" if event == events.REACTION_ADD else "delete"
            entry.involves(payload.user_id)
            entry.line("emoji", str(payload.emoji))
            entry.line("channel", fmt_channel(channel) if channel else f"<#{payload.channel_id}>")
            link = (f"https://discord.com/channels/{guild.id}/{payload.channel_id}/"
                    f"{payload.message_id}")
            entry.url(link)
            entry.line("message_id", f"`{payload.message_id}`")
            await self._relay(guild, entry)
        except Exception as e:  # noqa: BLE001
            logger.warning(f"[Surveillance] Could not relay a reaction: {e}", exc_info=True)

    async def _entry(self, guild, event: str, member) -> LogEntry:
        locale = await guild_locale(self.bot, guild)
        entry = LogEntry(f"surveillance.{event}", locale)
        entry.title(t(f"modules.surveillance.events.{event}", locale=locale))
        if member is not None:
            entry.subject(member)
        return entry

    async def _relay(self, guild, entry: LogEntry) -> None:
        cog = self.bot.get_cog("ServerLogs")
        if cog is not None:
            await self.bot.surveillance.deliver(cog.service, guild, entry, [])


async def setup(bot):
    await bot.add_cog(Surveillance(bot))
    bot.register_module_commands(MODULE_ID, [surveillance_group])
