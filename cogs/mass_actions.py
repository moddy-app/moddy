"""Mass actions: ``/roles add | remove``, ``/unban-all``, ``/mass-ban``, ``/mass-kick``.

Thin adapters over ``services/mass_actions.py`` (docs/features/MASS_ACTIONS.md),
plus the loop that continues what a restart interrupted.
"""

from __future__ import annotations

import logging
from typing import Optional

import discord
from discord import app_commands
from discord.ext import commands, tasks

from actions.adapters.slash import context_from_interaction, result_view
from massactions.core import (
    ADD_ROLE, BAN, BOTS, EVERYONE, HUMANS, KICK, LIST, REMOVE_ROLE, UNBAN_ALL, WITH_ROLE,
    WITHOUT_ROLE,
)
from services.mass_action_service import MassActionRunner
from services.mass_actions import static_refusal
from utils.errors import BotMissingPermissions
from utils.i18n import i18n
from utils.mass_action_views import MembersModal, prepare

logger = logging.getLogger("moddy.cogs.mass_actions")

RESUME_SECONDS = 30

Reason = app_commands.Range[str, 1, 300]
Members = app_commands.Range[str, 1, 6000]
TARGET_CHOICES = [
    app_commands.Choice(name="A list of members", value=LIST),
    app_commands.Choice(name="The whole server", value=EVERYONE),
    app_commands.Choice(name="Humans only", value=HUMANS),
    app_commands.Choice(name="Bots only", value=BOTS),
    app_commands.Choice(name="Members with a role", value=WITH_ROLE),
    app_commands.Choice(name="Members without a role", value=WITHOUT_ROLE),
]


def _missing_here(interaction: discord.Interaction) -> list:
    """The followed message lives in this channel for as long as the action runs."""
    perms = interaction.app_permissions
    if not perms.view_channel:
        return ["view_channel"]
    send = ("send_messages_in_threads" if isinstance(interaction.channel, discord.Thread)
            else "send_messages")
    return [] if getattr(perms, send) else [send]


async def _begin(interaction: discord.Interaction, kind: str, *, target: Optional[str] = None,
                 role: Optional[discord.Role] = None, members: Optional[str] = None,
                 filter_role: Optional[discord.Role] = None, reason: Optional[str] = None):
    missing = _missing_here(interaction)
    if missing:
        raise BotMissingPermissions(missing)
    refusal = static_refusal(kind, context_from_interaction(interaction))
    if refusal is not None:
        # Said before a form is filled in for nothing.
        await interaction.response.send_message(
            view=result_view(refusal, i18n.get_user_locale(interaction)), ephemeral=True)
        return
    if target == LIST and not members and filter_role is None:
        await interaction.response.send_modal(MembersModal(
            interaction.client, kind, i18n.get_user_locale(interaction),
            role_id=role.id if role else None, reason=reason))
        return
    await interaction.response.defer(ephemeral=True, thinking=True)
    await prepare(interaction, kind, target=target, role_id=role.id if role else None,
                  filter_role_id=filter_role.id if filter_role else None, members=members,
                  reason=reason)


class MassActions(commands.Cog):
    roles = app_commands.Group(
        name="roles", description="Give or take a role from many members", guild_only=True,
        default_permissions=discord.Permissions(manage_roles=True))

    def __init__(self, bot):
        self.bot = bot
        bot.mass_actions = MassActionRunner(bot)

    async def cog_load(self):
        self.resume_loop.start()

    async def cog_unload(self):
        self.resume_loop.cancel()
        await self.bot.mass_actions.close()

    @roles.command(name="add", description="Give a role to a list of members or to the whole server")
    @app_commands.describe(
        role="The role to give or take", target="Who is concerned",
        members="Mentions or IDs (leave empty to open a form)",
        filter_role="For “with a role” or “without a role”: the role to look at")
    @app_commands.choices(target=TARGET_CHOICES)
    async def roles_add(self, interaction: discord.Interaction, role: discord.Role,
                        target: app_commands.Choice[str], members: Optional[Members] = None,
                        filter_role: Optional[discord.Role] = None):
        await _begin(interaction, ADD_ROLE, target=target.value, role=role, members=members,
                     filter_role=filter_role)

    @roles.command(name="remove",
                   description="Take a role from a list of members or from the whole server")
    @app_commands.describe(
        role="The role to give or take", target="Who is concerned",
        members="Mentions or IDs (leave empty to open a form)",
        filter_role="For “with a role” or “without a role”: the role to look at")
    @app_commands.choices(target=TARGET_CHOICES)
    async def roles_remove(self, interaction: discord.Interaction, role: discord.Role,
                           target: app_commands.Choice[str], members: Optional[Members] = None,
                           filter_role: Optional[discord.Role] = None):
        await _begin(interaction, REMOVE_ROLE, target=target.value, role=role, members=members,
                     filter_role=filter_role)

    @app_commands.command(name="unban-all", description="Lift every ban of the server")
    @app_commands.guild_only()
    @app_commands.default_permissions(ban_members=True)
    @app_commands.describe(reason="Written in the audit log")
    async def unban_all(self, interaction: discord.Interaction, reason: Optional[Reason] = None):
        await _begin(interaction, UNBAN_ALL, reason=reason)

    @app_commands.command(name="mass-ban", description="Ban a list of people, on the server or not")
    @app_commands.guild_only()
    @app_commands.default_permissions(ban_members=True)
    @app_commands.describe(members="Mentions or IDs (leave empty to open a form)",
                           reason="Written in the audit log")
    async def mass_ban(self, interaction: discord.Interaction, members: Optional[Members] = None,
                       reason: Optional[Reason] = None):
        await _begin(interaction, BAN, target=LIST, members=members, reason=reason)

    @app_commands.command(name="mass-kick", description="Kick a list of members")
    @app_commands.guild_only()
    @app_commands.default_permissions(kick_members=True)
    @app_commands.describe(members="Mentions or IDs (leave empty to open a form)",
                           reason="Written in the audit log")
    async def mass_kick(self, interaction: discord.Interaction, members: Optional[Members] = None,
                        reason: Optional[Reason] = None):
        await _begin(interaction, KICK, target=LIST, members=members, reason=reason)

    # -- after a restart ----------------------------------------------------- #

    @tasks.loop(seconds=RESUME_SECONDS)
    async def resume_loop(self):
        if not self.bot.db or not self.bot.db.pool:
            return
        try:
            from utils import step_icons
            if await self.bot.mass_actions.resume_stale():
                await step_icons.load(self.bot)
        except Exception as exc:  # noqa: BLE001 - the loop must survive a DB hiccup
            logger.error("Could not resume mass actions: %s", exc, exc_info=True)

    @resume_loop.before_loop
    async def _before_resume(self):
        await self.bot.wait_until_ready()

    @commands.Cog.listener()
    async def on_guild_remove(self, guild: discord.Guild):
        if not self.bot.db or not self.bot.db.pool:
            return
        try:
            await self.bot.mass_actions.drop_guild(guild.id)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Mass action of %s not dropped: %s", guild.id, exc)


async def setup(bot):
    await bot.add_cog(MassActions(bot))
