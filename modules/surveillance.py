"""
Surveillance module — watch one member for a limited time.

A moderator opens a surveillance on a member (``/surveillance open``). Two ways
of being told about what they do:

- **ping**: the server logs ping a role on each log about the member
  (needs the Logs module);
- **forum**: one post per member, the logs about them (and their messages and
  reactions) are written in it, with or without a ping.

The pieces:

- ``core/surveillance/``           — actions that can be watched, stored config
- ``services/surveillance_service.py`` — lifecycle, delivery, purge
- ``services/surveillance_actions.py`` — the actions (open, pause, resume, end)
- ``cogs/surveillance.py``         — commands, message / reaction listeners, sweeper
- ``utils/surveillance_views.py``  — the setup card
- ``modules/configs/surveillance_config.py`` — the /config panel

See docs/features/SURVEILLANCE.md.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import discord
from pydantic import BaseModel, ConfigDict, Field

from core.surveillance import config as core
from modules.config_schema import Snowflake
from modules.module_manager import ModuleBase
from utils.bot_permissions import WRITE_IN_POSTS, channel_map, channel_validation_error
from utils.i18n import t

logger = logging.getLogger("moddy.modules.surveillance")

MODULE_ID = "surveillance"

#: What the forum needs: create posts, write in them, delete the ended ones.
FORUM_PERMISSIONS = ["view_channel", "send_messages", WRITE_IN_POSTS, "embed_links",
                     "attach_files", "manage_threads"]


class SurveillanceSchema(BaseModel):
    """The stored config, for the dashboard and the shades."""

    model_config = ConfigDict(extra="allow")

    forum_channel_id: Optional[Snowflake] = Field(
        None, description="Forum where each watched member gets a post.")
    ping_role_ids: List[Snowflake] = Field(
        default_factory=list, max_length=core.MAX_PING_ROLES,
        description="Roles pinged when a surveillance asks for a ping.")
    staff_role_ids: List[Snowflake] = Field(
        default_factory=list, max_length=core.MAX_STAFF_ROLES,
        description="Roles allowed to use /surveillance, besides Manage Server.")
    max_duration_days: int = Field(
        core.DEFAULT_MAX_DAYS, ge=1, le=core.MAX_DAYS,
        description="Longest a surveillance may last, in days.")
    retention_days: int = Field(
        core.DEFAULT_RETENTION_DAYS, ge=1, le=core.MAX_RETENTION_DAYS,
        description="Days an ended surveillance (and its forum post) is kept before deletion.")


class SurveillanceModule(ModuleBase):
    MODULE_ID = MODULE_ID
    CONFIG_DELETABLE = True
    MODULE_NAME = "Surveillance"
    MODULE_DESCRIPTION = "Watch one member's activity for a limited time"
    # No icon yet: see docs/features/SURVEILLANCE.md.
    MODULE_EMOJI = ""
    MODULE_ORDER = 26
    REQUIRED_BOT_PERMISSIONS: List[str] = []
    SENDS_MESSAGES = False
    CONFIG_SCHEMA = SurveillanceSchema

    @classmethod
    def channel_requirements(cls, config):
        return channel_map((config.get("forum_channel_id"), FORUM_PERMISSIONS))

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.settings: Dict[str, Any] = core.default_config()

    def get_default_config(self) -> Dict[str, Any]:
        return core.default_config()

    def config_for_schema(self, stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        merged = dict(stored or {})
        merged.update(core.normalize(stored))
        return merged

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        try:
            self.config = config_data or {}
            self.settings = core.normalize(self.config)
            self.enabled = bool(self.settings["forum_channel_id"]
                                or self.settings["ping_role_ids"])
            return True
        except Exception as e:
            logger.error(f"Error loading surveillance config: {e}", exc_info=True)
            return False

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        from utils.guild_language import guild_locale

        locale = await guild_locale(self.bot, self.guild_id)
        settings = core.normalize(config_data)

        def err(key: str, **kwargs):
            return False, t(f"modules.surveillance.errors.{key}", locale=locale, **kwargs)

        if not settings["forum_channel_id"] and not settings["ping_role_ids"]:
            return err("nothing_set")
        for key, maximum in (("staff_role_ids", core.MAX_STAFF_ROLES),
                             ("ping_role_ids", core.MAX_PING_ROLES)):
            if len(config_data.get(key) or []) > maximum:
                return err("too_many_roles", max=maximum)

        guild = self.bot.get_guild(self.guild_id) if self.bot else None
        if guild is None:
            return True, None
        forum_id = settings["forum_channel_id"]
        if forum_id:
            channel = guild.get_channel(forum_id)
            if not isinstance(channel, discord.ForumChannel) or channel.is_media():
                return err("forum_type")
            error = channel_validation_error(channel, guild, FORUM_PERMISSIONS, locale)
            if error:
                return False, error
        me = guild.me
        for role_id in settings["ping_role_ids"]:
            role = guild.get_role(role_id)
            if role is None or role.is_default():
                return err("role_not_found")
            # A ping that pings nobody is worse than no ping.
            if not role.mentionable and not (me and me.guild_permissions.mention_everyone):
                return err("role_not_pingable", role=role.mention)
        return True, None

    # ----------------------------------------------------------------- #

    @staticmethod
    def outranks(actor: Any, target: Any) -> bool:
        """Nobody watches the owner, nor someone at or above their own role."""
        guild = getattr(target, "guild", None) or getattr(actor, "guild", None)
        owner_id = getattr(guild, "owner_id", None)
        if target.id == owner_id:
            return False
        if actor.id == owner_id:
            return True
        return actor.top_role.position > target.top_role.position

    def can_manage(self, member: Any) -> bool:
        """Who may use /surveillance: Manage Server, or a configured role."""
        perms = getattr(member, "guild_permissions", None)
        if perms is not None and (perms.administrator or perms.manage_guild):
            return True
        role_ids = {role.id for role in getattr(member, "roles", []) or []}
        return bool(role_ids & set(self.settings["staff_role_ids"]))

    async def on_config_deleted(self) -> None:
        """Nothing watches without a config: every running surveillance ends."""
        service = getattr(self.bot, "surveillance", None)
        if service is not None:
            await service.end_all(self.guild_id)
