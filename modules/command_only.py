"""
Command-only channels: a message typed there is deleted, commands still work.

Slash commands create no message. A Moddy text command is deleted like the
rest, but its answer is kept (``ReplyTracker.keep``). See
docs/features/COMMAND_ONLY.md.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, List, Optional, Tuple

import discord
from discord import ui
from pydantic import BaseModel, Field

from core.commandonly import rules
from modules.config_schema import Snowflake
from modules.module_manager import ModuleBase
from utils.bot_permissions import can_act_in, channel_map, channel_validation_error
from utils.emojis import COMMANDS
from utils.i18n import t

logger = logging.getLogger("moddy.modules.command_only")

MODULE_ID = "command_only"
WARNING_SECONDS = 5
#: A typed command reads its files from Discord: leave them a moment.
ATTACHMENT_GRACE = 5


async def removes(bot, message: discord.Message) -> bool:
    """Whether this module deletes ``message``. For the features that would
    otherwise react to it (XP, translations, music links…). Never raises."""
    try:
        if message.guild is None or not bot.module_manager:
            return False
        module = await bot.module_manager.get_module_instance(message.guild.id, MODULE_ID)
        return bool(module and module.enabled
                    and rules.removes(message, module.settings, bot.user.id))
    except Exception:  # noqa: BLE001 - never costs the other features
        logger.warning("Could not check a command-only channel", exc_info=True)
        return False


class CommandOnlyConfig(BaseModel):
    """``guilds.data.modules.command_only``."""

    model_config = {"extra": "allow"}

    channel_ids: List[Snowflake] = Field(
        default_factory=list, max_length=rules.MAX_CHANNELS,
        description="Channels where typed messages are deleted.")
    exempt_role_ids: List[Snowflake] = Field(
        default_factory=list, max_length=rules.MAX_EXEMPT_ROLES,
        description="Roles allowed to write, besides Manage Messages.")
    warning: bool = Field(True, description="Show a short notice when deleting.")
    delete_bots: bool = Field(
        False, description="Also delete other bots' messages (slash answers are kept).")


class CommandOnlyModule(ModuleBase):
    MODULE_ID = MODULE_ID
    CONFIG_DELETABLE = True
    MODULE_NAME = "Command channels"
    MODULE_DESCRIPTION = "Supprime les messages : seules les commandes restent"
    MODULE_EMOJI = COMMANDS
    MODULE_ORDER = 71
    CONFIG_SCHEMA = CommandOnlyConfig
    # Everything is per channel: see channel_requirements().
    REQUIRED_BOT_PERMISSIONS: List[str] = []

    @classmethod
    def channel_requirements(cls, config):
        return channel_map(*(
            (channel_id, ["view_channel", "manage_messages"])
            for channel_id in (config.get("channel_ids") or [])
        ))

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.settings: Dict[str, Any] = rules.normalize_config(None)
        self._warned: Dict[Tuple[int, int], float] = {}

    def get_default_config(self) -> Dict[str, Any]:
        return {"channel_ids": [], "exempt_role_ids": [], "warning": True,
                "delete_bots": False}

    def config_for_schema(self, stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        config = rules.normalize_config(stored)
        config.pop("state", None)
        config.pop("app", None)
        return config

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        try:
            self.config = config_data
            self.settings = rules.normalize_config(config_data)
            self.enabled = bool(self.settings["channel_ids"])
            return True
        except Exception as e:  # noqa: BLE001
            logger.error(f"Error loading command_only config: {e}")
            return False

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        channels = config_data.get("channel_ids")
        # No channel is a valid, unfinished setup ("to complete" on the
        # dashboard): the module simply does not run.
        if not isinstance(channels, list):
            return False, "La liste des salons est invalide"
        if len(channels) > rules.MAX_CHANNELS:
            return False, f"Maximum {rules.MAX_CHANNELS} salons"
        guild = self.bot.get_guild(self.guild_id)
        if not guild:
            return False, "Serveur introuvable"
        from utils.guild_language import guild_locale
        locale = await guild_locale(self.bot, guild)
        for channel_id in channels:
            channel = guild.get_channel(int(channel_id))
            if channel is None:
                return False, f"Salon `{channel_id}` introuvable"
            error = channel_validation_error(
                channel, guild, ["view_channel", "manage_messages"], locale)
            if error:
                return False, error
        return True, None

    async def on_message(self, message: discord.Message) -> bool:
        """Delete ``message`` if it has no place here. True when it is going."""
        if not self.enabled or not rules.removes(message, self.settings, self.bot.user.id):
            return False
        me = message.guild.me
        if me is None or not can_act_in(message.channel, me, ["manage_messages"]):
            return False
        self.bot.spawn(self._remove(message))
        return True

    async def _remove(self, message: discord.Message) -> None:
        text_commands = self.bot.text_commands
        # Before deleting: otherwise the answer to a typed command goes with it.
        text_commands.replies.keep(message)
        try:
            if message.attachments and await text_commands.is_command(message):
                await asyncio.sleep(ATTACHMENT_GRACE)
            await message.delete()
        except discord.NotFound:
            return
        except discord.HTTPException as e:
            logger.debug(f"Could not delete in a command-only channel "
                         f"(guild {self.guild_id}): {e}")
            return
        if self.settings["warning"] and not message.author.bot \
                and message.webhook_id is None:
            await self._warn(message)

    async def _warn(self, message: discord.Message) -> None:
        now = time.monotonic()
        key = (message.channel.id, message.author.id)
        if now - self._warned.get(key, float("-inf")) < WARNING_SECONDS:
            return
        if len(self._warned) > 1000:
            self._warned.clear()
        self._warned[key] = now
        from utils.guild_language import guild_locale
        locale = await guild_locale(self.bot, message.guild)
        view = ui.LayoutView(timeout=None)
        view.add_item(ui.TextDisplay(t(
            "modules.command_only.warning", locale=locale,
            user=message.author.mention)))
        try:
            await message.channel.send(
                view=view, delete_after=WARNING_SECONDS, silent=True,
                allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as e:
            logger.debug(f"Could not warn in guild {self.guild_id}: {e}")