"""
Staff team module — hierarchy, ranks and absences of a server's staff.

The server describes its ladders (grades = Discord roles, grouped in poles).
Who holds which post is read from those roles; ``/rank`` and ``/derank`` change
them, ``/absence`` declares time off, ``/staff`` shows the team. Recruitment is
a separate module shown on the same /config entry (``CONFIG_PARENT``).

- ``core/staff/rules.py``           — config, hierarchy, rights, plans (pure)
- ``services/staff_service.py``     — roles, history, absences, dashboard tasks
- ``services/staff_actions.py``     — the four actions
- ``utils/staff_views.py``          — command screens and channel cards
- ``modules/configs/staff_config.py`` — the /config panel

See docs/features/STAFF_TEAM.md.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import discord
from pydantic import BaseModel, Field

from core.staff import rules
from modules import config_schema as cs
from modules.module_manager import ModuleBase
from utils.bot_permissions import channel_map, channel_validation_error
from utils.emojis import GROUPS
from utils.i18n import t

logger = logging.getLogger("moddy.modules.staff")

MODULE_ID = "staff"
CHANNEL_PERMISSIONS = ["view_channel", "send_messages"]
CHANNEL_TYPES = [discord.ChannelType.text, discord.ChannelType.news]


class StaffPole(BaseModel):
    model_config = {"extra": "allow"}

    id: str = Field(..., max_length=16, description="Stable id (pl_xxxxxxxx).")
    name: str = Field("", max_length=rules.MAX_NAME, description="Name of the department.")
    color: Optional[int] = Field(None, ge=0, le=0xFFFFFF, description="Its colour.")
    role_ids: List[cs.Snowflake] = Field(
        default_factory=list, max_length=rules.MAX_COMMON_ROLES,
        description="Roles shared by everyone in the department.")


class StaffGrade(BaseModel):
    model_config = {"extra": "allow"}

    id: str = Field(..., max_length=16, description="Stable id (g_xxxxxxxx).")
    role_id: cs.Snowflake = Field(..., description="Discord role of the grade.")


class StaffLadder(BaseModel):
    model_config = {"extra": "allow"}

    id: str = Field(..., max_length=16, description="Stable id (l_xxxxxxxx).")
    pole_id: Optional[str] = Field(None, max_length=16, description="Its department.")
    manager_grade_id: Optional[str] = Field(
        None, max_length=16, description="Grade that manages this ladder (none = top).")
    grades: List[StaffGrade] = Field(
        ..., min_length=1, max_length=rules.MAX_GRADES,
        description="Grades from the highest to the lowest.")


class StaffRanks(BaseModel):
    model_config = {"extra": "allow"}

    enabled: bool = Field(True, description="Whether /rank and /derank work.")
    announce_channel_id: Optional[cs.Snowflake] = Field(
        None, description="Channel announcing arrivals and promotions.")
    log_channel_id: Optional[cs.Snowflake] = Field(
        None, description="Channel logging every change.")
    notify_member: bool = Field(True, description="DM the member on a change.")
    reason_required: bool = Field(False, description="Whether a reason is mandatory.")


class StaffAbsences(BaseModel):
    model_config = {"extra": "allow"}

    enabled: bool = Field(False, description="Whether /absence works.")
    channel_id: Optional[cs.Snowflake] = Field(None, description="Channel of the requests.")
    approval_required: bool = Field(True, description="Whether a manager must accept.")
    absent_role_id: Optional[cs.Snowflake] = Field(
        None, description="Role held during the absence.")
    max_days: int = Field(rules.DEFAULT_MAX_DAYS, ge=0, le=rules.MAX_ABSENCE_DAYS,
                          description="Longest absence in days (0 = no limit).")
    notify_managers: bool = Field(True, description="Mention the managers on a request.")


class StaffConfig(BaseModel):
    """The stored ``guilds.data.modules.staff`` JSON."""

    model_config = {"extra": "allow"}

    poles: List[StaffPole] = Field(default_factory=list, max_length=rules.MAX_POLES,
                                   description="Departments.")
    ladders: List[StaffLadder] = Field(default_factory=list, max_length=rules.MAX_LADDERS,
                                       description="Progressions, in display order.")
    staff_role_ids: List[cs.Snowflake] = Field(
        default_factory=list, max_length=rules.MAX_COMMON_ROLES,
        description="Roles shared by the whole staff.")
    ranks: StaffRanks = Field(default_factory=StaffRanks, description="Rank changes.")
    absences: StaffAbsences = Field(default_factory=StaffAbsences, description="Absences.")


class StaffModule(ModuleBase):
    """Hierarchy, ranks and absences of the server's staff."""

    MODULE_ID = MODULE_ID
    CONFIG_DELETABLE = True
    MODULE_NAME = "Staff team"
    MODULE_DESCRIPTION = "Staff hierarchy, ranks, absences and recruitment"
    MODULE_EMOJI = GROUPS  # the crossed tools once uploaded (utils/staff_icons.py)
    MODULE_ORDER = 23
    CONFIG_SCHEMA = StaffConfig
    # Manage Roles is checked at save time, only once grades exist: this screen
    # also leads to recruitment, which needs no role.
    REQUIRED_BOT_PERMISSIONS: List[str] = []

    @classmethod
    def channel_requirements(cls, config):
        config = rules.normalize_config(config)
        return channel_map(*[(cid, CHANNEL_PERMISSIONS) for cid in (
            config["ranks"]["announce_channel_id"], config["ranks"]["log_channel_id"],
            config["absences"]["channel_id"])])

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.settings: Dict[str, Any] = rules.default_config()

    def get_default_config(self) -> Dict[str, Any]:
        return rules.default_config()

    def config_for_schema(self, stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        return rules.normalize_config(stored)

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        try:
            self.config = config_data
            self.settings = rules.normalize_config(config_data)
            self.enabled = bool(self.settings["ladders"])
            if self.bot is not None:
                from services.staff_service import get_service

                get_service(self.bot).config_loaded(self.guild_id, self.settings)
            return True
        except Exception as e:
            logger.error(f"Error loading staff config: {e}", exc_info=True)
            return False

    async def authorize_change(self, previous, new, actor_id, locale) -> Optional[str]:
        """``staff_role_above_you``: nobody makes Moddy hand out a role they could not."""
        from services.staff_service import role_above_actor
        from utils.members import get_or_fetch_member

        previous, new = rules.normalize_config(previous), rules.normalize_config(new)
        added = rules.added_role_ids(previous, new) | rules.reshaped_role_ids(previous, new)
        guild = self.bot.get_guild(self.guild_id) if self.bot else None
        if not added or guild is None or actor_id is None:
            return None
        actor = await get_or_fetch_member(guild, actor_id)
        if actor is None or role_above_actor(guild, actor, added):
            return t("modules.staff.errors.staff_role_above_you", locale=locale)
        return None

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        from utils.guild_language import guild_locale

        locale = await guild_locale(self.bot, self.guild_id)

        def error(key: str) -> tuple[bool, str]:
            return False, t(f"modules.staff.errors.{key}", locale=locale)

        ladders = config_data.get("ladders") or []
        if (len(ladders) > rules.MAX_LADDERS
                or len(config_data.get("poles") or []) > rules.MAX_POLES
                or sum(len(l.get("grades") or []) for l in ladders) > rules.MAX_GRADES):
            return error("limits")
        config = rules.normalize_config(config_data)
        problem = rules.config_problem(config)
        if problem:
            return error(problem)

        guild = self.bot.get_guild(self.guild_id) if self.bot else None
        if guild is None:
            return True, None
        previous = self.settings
        for role_id in rules.added_role_ids(previous, config):
            role = guild.get_role(role_id)
            if role is None:
                return error("staff_role_not_found")
            if role.is_default():
                return error("staff_role_everyone")
            if role.managed:
                return error("staff_role_managed")
        # A role above Moddy is only warned about on screen: the action refuses it.
        if rules.managed_roles_of_config(config):
            me = guild.me
            if me is not None and not me.guild_permissions.manage_roles:
                return error("missing_manage_roles")
        for channel_id in self.channel_requirements(config):
            channel = guild.get_channel(channel_id)
            if channel is None:
                continue  # deleted since: must not block the other settings
            problem = channel_validation_error(channel, guild, CHANNEL_PERMISSIONS, locale)
            if problem:
                return False, problem
        return True, None
