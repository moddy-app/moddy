"""``/message``: post a message as Moddy, and edit it afterwards.

The cards are in ``utils/custom_message_views.py``, the work goes through
``services/custom_message_actions.py``, and ``handle_backend_task`` does what
the dashboard asks on ``moddy:tasks``. See docs/features/CUSTOM_MESSAGES.md.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Dict, List, Optional, Union

import discord
from discord import app_commands
from discord.ext import commands

from actions import runner
from actions.spec import ActionContext, Actor
from core.custommessages import model
from moddy.app_commands import answer_on_click
from services.custom_message_service import (
    CHANNEL_TYPES, CustomMessageService, bot_gaps, resolve_channel,
)
from utils.bot_permissions import channel_missing
from utils.custom_message_views import MessageModal, draft_card, invalid_card
from utils.errors import (
    BotMissingPermissions, InvalidInput, MissingPermissions, NotFound, Unavailable,
)
from utils.i18n import i18n, t
from utils.members import get_or_fetch_member

logger = logging.getLogger("moddy.cogs.custom_messages")

HELP_CATEGORY = "server"

#: ``moddy:tasks`` type -> action.
TASKS = {"custom_message_send": "custom_messages.send", "custom_message_edit": "custom_messages.edit"}

#: A message link, or the id alone.
_REFERENCE = re.compile(r"(?:channels/\d{17,20}/\d{17,20}/)?(\d{17,20})/?$")

MessageChannel = Union[discord.TextChannel, discord.VoiceChannel, discord.StageChannel,
                       discord.Thread]


def _check_author(interaction: discord.Interaction) -> None:
    if not interaction.permissions.manage_guild:
        raise MissingPermissions(["manage_guild"])


def _check_channel(interaction: discord.Interaction, channel, *, editing: bool = False) -> None:
    """Both the author and Moddy, in the channel the message goes to."""
    if not isinstance(channel, CHANNEL_TYPES):
        raise InvalidInput(key="custom_message_channel")
    missing = channel_missing(channel, interaction.user, ["view_channel", "send_messages"])
    if missing:
        raise MissingPermissions(missing)
    missing = bot_gaps(channel, editing=editing)
    if missing:
        raise BotMissingPermissions(missing)


class CustomMessages(commands.Cog):
    group = app_commands.Group(
        name="message", description="Post and edit messages as Moddy", guild_only=True,
        default_permissions=discord.Permissions(manage_guild=True))

    def __init__(self, bot):
        self.bot = bot
        bot.custom_messages = CustomMessageService(bot)

    def _db(self):
        db = self.bot.db
        if db is None or getattr(db, "pool", None) is None:
            raise Unavailable()
        return db

    @group.command(name="send", description="Post a message as Moddy")
    @app_commands.describe(channel="Where to post it (this channel by default)",
                           template="A template saved on the dashboard")
    async def send(self, interaction: discord.Interaction,
                   channel: Optional[MessageChannel] = None,
                   template: Optional[str] = None):
        _check_author(interaction)
        target = channel or interaction.channel
        if channel is not None:
            # An option only carries a partial channel: read the real one.
            target = interaction.guild.get_channel_or_thread(channel.id) or interaction.channel
        _check_channel(interaction, target)
        db = self._db()
        locale = i18n.get_user_locale(interaction)
        if template is None:
            await interaction.response.send_modal(MessageModal(locale, channel_id=target.id))
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        payload = await self._template(interaction.guild_id, template)
        await self._preview(interaction, target.id, payload, locale)

    @group.command(name="edit", description="Edit a message posted with /message")
    @app_commands.describe(message="The message: pick it, or paste its link",
                           template="Replace its content with this template")
    async def edit(self, interaction: discord.Interaction, message: str,
                   template: Optional[str] = None):
        _check_author(interaction)
        found = _REFERENCE.search(message.strip())
        if found is None:
            raise NotFound(key="custom_message_unknown")
        db = self._db()
        await interaction.response.defer(ephemeral=True, thinking=True)
        row = await db.get_custom_message(interaction.guild_id, int(found.group(1)))
        if row is None:
            raise NotFound(key="custom_message_unknown")
        channel = await resolve_channel(interaction.guild, row["channel_id"])
        if channel is None:
            raise NotFound(key="custom_message_unknown")
        _check_channel(interaction, channel, editing=True)
        payload = row["payload"] if template is None else \
            await self._template(interaction.guild_id, template)
        await self._preview(interaction, channel.id, payload,
                            i18n.get_user_locale(interaction), message_id=row["message_id"])

    async def _template(self, guild_id: int, reference: str) -> Dict[str, Any]:
        row = await self._db().get_message_template(guild_id, reference)
        if row is None:
            raise NotFound(key="custom_message_template")
        return row["payload"]

    async def _preview(self, interaction, channel_id: int, payload, locale: str,
                       message_id: Optional[int] = None) -> None:
        try:
            checked = model.parse(payload)
        except model.InvalidMessage as error:
            await interaction.followup.send(view=invalid_card(error, locale), ephemeral=True)
            return
        # Typed as text, the preview opens from a click that runs the command
        # again: the draft is only saved then.
        if await answer_on_click(interaction):
            return
        db = self._db()
        draft_id = await db.create_message_draft(
            interaction.guild_id, interaction.user.id, channel_id, checked.stored(),
            message_id=message_id)
        draft = await db.get_message_draft(draft_id)
        await interaction.followup.send(view=draft_card(draft_id, draft, locale), ephemeral=True)

    # -- autocomplete ------------------------------------------------------ #

    @send.autocomplete("template")
    @edit.autocomplete("template")
    async def template_choices(self, interaction: discord.Interaction,
                               current: str) -> List[app_commands.Choice[str]]:
        if not interaction.permissions.manage_guild:
            return []
        try:
            rows = await self._db().list_message_templates(interaction.guild_id)
        except Exception:  # noqa: BLE001 - an empty list rather than an error
            logger.debug("Message templates not listed", exc_info=True)
            return []
        needle = current.casefold()
        return [app_commands.Choice(name=row["name"][:100], value=str(row["id"]))
                for row in rows if needle in row["name"].casefold()][:25]

    @edit.autocomplete("message")
    async def message_choices(self, interaction: discord.Interaction,
                              current: str) -> List[app_commands.Choice[str]]:
        if not interaction.permissions.manage_guild:
            return []
        try:
            rows = await self._db().list_custom_messages(interaction.guild_id, limit=50)
        except Exception:  # noqa: BLE001
            logger.debug("Custom messages not listed", exc_info=True)
            return []
        guild, needle = interaction.guild, current.casefold()
        choices = []
        for row in rows:
            channel = guild.get_channel_or_thread(row["channel_id"])
            # Someone only sees the messages of channels they can see.
            if channel is None or not channel.permissions_for(interaction.user).view_channel:
                continue
            visible = channel.permissions_for(guild.me).view_channel
            title = model.summary(row["payload"]) or t(
                "commands.message.card.no_text", locale=i18n.get_user_locale(interaction))
            name = f"#{channel.name} · {title}" if visible else title
            if needle in name.casefold() or needle in str(row["message_id"]):
                choices.append(app_commands.Choice(name=name[:100], value=str(row["message_id"])))
        return choices[:25]

    # -- dashboard (moddy:tasks) ------------------------------------------- #

    @staticmethod
    def handles(task_type: str) -> bool:
        return task_type in TASKS

    async def handle_backend_task(self, task_type: str, guild_id: int,
                                  payload: Dict[str, Any]) -> Dict[str, Any]:
        """Run an action for ``payload["actor_id"]``: same checks as in Discord."""
        guild = self.bot.get_guild(guild_id)
        if guild is None:
            return {"ok": False, "error": "guild_not_found"}
        try:
            member = await get_or_fetch_member(guild, int(payload["actor_id"]))
        except (KeyError, TypeError, ValueError):
            member = None
        if member is None:
            return {"ok": False, "error": "actor_not_found"}
        try:
            channel = await resolve_channel(guild, int(payload["channel_id"]))
        except (KeyError, TypeError, ValueError):
            channel = None
        if channel is None:
            return {"ok": False, "error": "channel_unknown"}
        params = {"message": payload.get("message")}
        if task_type == "custom_message_edit":
            params["message_id"] = payload.get("message_id")
        ctx = ActionContext(bot=self.bot, guild=guild, channel=channel,
                            locale=payload.get("locale"),
                            actor=Actor(surface="dashboard", member=member, user_id=member.id))
        result = await runner.run(TASKS[task_type], ctx, params)
        if result.ok:
            return {"ok": True, "data": result.data}
        return {"ok": False, "error": result.reason_code or result.status,
                "error_info": result.reason_vars}


async def setup(bot):
    await bot.add_cog(CustomMessages(bot))
