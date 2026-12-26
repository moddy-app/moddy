"""
Temporary voice channels module — "join to create".

A member joins a *creator* voice channel; Moddy creates a voice channel named
after them, moves them in, and posts a control panel in the channel's own chat:
rename, user limit, lock, hide, invite, kick, block, transfer, a waiting room.
The channel disappears once it has been empty long enough — including when the
bot was down while it emptied.

The pieces:

- ``core/tempvoice/``                        — pure rules (config, names, overwrites, who may do what)
- ``db/repositories/temp_voice.py``     — live channels, access lists, activity log
- ``services/temp_voice_service.py``    — everything that touches Discord (``bot.temp_voice``)
- ``cogs/temp_voice.py``                — gateway events + sweeper + boot recovery
- ``utils/temp_voice_views.py``         — panel, pickers, waiting room card, log card
- ``modules/configs/temp_voice_config.py`` — the /config panel

See docs/features/TEMP_VOICE.md.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import discord
from pydantic import BaseModel, Field

from modules.config_schema import Snowflake
from modules.module_manager import ModuleBase
from core.tempvoice.config import (
    ACTIONS, EMPTY_DELAYS, MAX_CREATORS, MAX_MANAGER_ROLES, MAX_NAME_TEMPLATE,
    MAX_PER_USER_CHOICES, MODULE_ID, OWNER_LEFT_CHOICES, WAITING_ROOM_CHOICES,
    config_problems, normalize_config,
)
from utils.bot_permissions import channel_map, channel_validation_error
from utils.emojis import TEMP_VOICE
from utils.i18n import t

logger = logging.getLogger("moddy.modules.temp_voice")


class TempVoiceConfig(BaseModel):
    """``guilds.data.modules.temp_voice`` (see docs/features/TEMP_VOICE.md)."""

    model_config = {"extra": "allow"}

    creator_channel_ids: List[Snowflake] = Field(
        default_factory=list, max_length=MAX_CREATORS,
        description="Voice channels that create a personal channel for whoever joins them.")
    category_id: Optional[Snowflake] = Field(
        default=None,
        description="Category the created channels are placed in; empty = the creator channel's own category.")
    name_template: str = Field(
        default="{user}", max_length=MAX_NAME_TEMPLATE,
        description="Name of a created channel. Placeholders: {user} (display name), "
                    "{username}, {count} (number of temporary channels in the server).")
    default_limit: int = Field(
        default=0, ge=0, le=99, description="User limit a new channel starts with; 0 = no limit.")
    max_limit: int = Field(
        default=99, ge=2, le=99, description="Highest user limit an owner may set.")
    default_locked: bool = Field(
        default=False, description="Whether a new channel starts locked (only invited members can join).")
    actions: List[str] = Field(
        default_factory=lambda: list(ACTIONS),
        description="Panel actions owners may use. One of: " + ", ".join(ACTIONS) + ".")
    empty_delay: int = Field(
        default=30, description="Seconds an empty channel lives before it is deleted. One of: "
                                + ", ".join(str(d) for d in EMPTY_DELAYS) + ".")
    max_per_user: int = Field(
        default=1, description="Channels one member may own at once. One of: "
                                + ", ".join(str(n) for n in MAX_PER_USER_CHOICES) + ".")
    owner_left: str = Field(
        default="claim", description="What happens when the owner leaves a channel that is still in use: "
                                      + ", ".join(OWNER_LEFT_CHOICES)
                                      + " (anyone inside may take it / ownership passes on / nothing).")
    waiting_room: str = Field(
        default="optional", description="Waiting room: " + ", ".join(WAITING_ROOM_CHOICES)
                                         + " (never / owner may open one / every channel gets one).")
    manager_role_ids: List[Snowflake] = Field(
        default_factory=list, max_length=MAX_MANAGER_ROLES,
        description="Moderator roles: they may use the panel of every temporary channel, like its owner, "
                    "and join the locked or hidden ones.")
    logs_channel_id: Optional[Snowflake] = Field(
        default=None, description="Text channel the activity log is posted in; empty = no log channel.")
    log_lifecycle: bool = Field(default=True, description="Log creations and deletions.")
    log_settings: bool = Field(default=True, description="Log changes of a channel's settings.")
    log_members: bool = Field(default=True, description="Log invitations, kicks, blocks and transfers.")


def _channel_needs(config: Dict[str, Any]) -> Dict[int, List[str]]:
    """Per-channel permissions the configuration implies (checked where Discord
    checks them, never guild-wide)."""
    pairs = []
    category = config.get("category_id")
    for creator_id in config.get("creator_channel_ids", []):
        pairs.append((creator_id, ["view_channel", "connect", "move_members"]
                      + ([] if category else ["manage_channels"])))
    pairs.append((category, ["view_channel", "manage_channels"]))
    pairs.append((config.get("logs_channel_id"), ["view_channel", "send_messages"]))
    return channel_map(*pairs)


class TempVoiceModule(ModuleBase):
    """Creates a voice channel per member who joins a creator channel."""

    MODULE_ID = MODULE_ID
    CONFIG_DELETABLE = True
    MODULE_NAME = "Temporary voice channels"
    MODULE_DESCRIPTION = "Voice channels created on demand, managed by their owner"
    MODULE_EMOJI = TEMP_VOICE
    # Right after Tickets: both open a private space on demand.
    MODULE_ORDER = 26
    CONFIG_SCHEMA = TempVoiceConfig
    # Guild-scoped: creating channels, writing their overwrites, moving members.
    # Channel-scoped needs (connect / move on the creator channels, the category,
    # the logs channel) are in channel_requirements.
    REQUIRED_BOT_PERMISSIONS = ["manage_channels", "manage_roles", "move_members"]

    @classmethod
    def channel_requirements(cls, config):
        return _channel_needs(normalize_config(config))

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.settings: Dict[str, Any] = normalize_config({})

    # ----------------------------------------------------------------- #
    # Configuration
    # ----------------------------------------------------------------- #

    def get_default_config(self) -> Dict[str, Any]:
        # No "enabled" flag: a module with creator channels is a module in use.
        return normalize_config({})

    def config_for_schema(self, stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        from minibots.ownership import APP_KEY
        from modules.module_manager import STATE_KEY
        config = normalize_config(stored or {})
        return {k: v for k, v in config.items() if k not in (STATE_KEY, APP_KEY)}

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        try:
            self.config = config_data
            self.settings = normalize_config(config_data)
            self.enabled = bool(self.settings["creator_channel_ids"])
            service = getattr(self.bot, "temp_voice", None)
            if service is not None:
                service.set_creators(self.guild_id, self.settings["creator_channel_ids"])
                service.set_moderators(self.guild_id, self.settings["manager_role_ids"])
            return True
        except Exception as e:
            logger.error(f"Error loading temp_voice config: {e}", exc_info=True)
            return False

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        locale = await self._locale()
        config = normalize_config(config_data)

        for key in config_problems(config):
            return False, t(f"modules.temp_voice.errors.{key}", locale=locale,
                            max=config["max_limit"])

        guild = self.bot.get_guild(self.guild_id) if self.bot else None
        if guild is None:
            return True, None

        for creator_id in config["creator_channel_ids"]:
            channel = guild.get_channel(creator_id)
            if not isinstance(channel, discord.VoiceChannel):
                return False, t("modules.temp_voice.errors.creator_type", locale=locale)
        category_id = config["category_id"]
        if category_id and not isinstance(guild.get_channel(category_id), discord.CategoryChannel):
            return False, t("modules.temp_voice.errors.category_type", locale=locale)
        logs_id = config["logs_channel_id"]
        if logs_id and not isinstance(guild.get_channel(logs_id), discord.TextChannel):
            return False, t("modules.temp_voice.errors.logs_type", locale=locale)

        # Every permission gap of every channel in one message.
        for channel_id, keys in _channel_needs(config).items():
            channel = guild.get_channel(channel_id)
            if channel is None:
                continue
            error = channel_validation_error(channel, guild, keys, locale)
            if error:
                return False, error
        return True, None

    # ----------------------------------------------------------------- #
    # Taking the module down
    # ----------------------------------------------------------------- #

    async def on_disable(self) -> None:
        service = getattr(self.bot, "temp_voice", None)
        if service is not None:
            service.set_creators(self.guild_id, [])

    async def on_config_deleted(self) -> None:
        # Deleting the configuration stops *creating*; channels that exist stay
        # until they empty, which the sweeper then does with the default delay.
        await self.on_disable()

    async def _locale(self) -> str:
        """Server language — validation errors are read by whoever saves."""
        from utils.guild_language import guild_locale
        return await guild_locale(self.bot, self.guild_id)
