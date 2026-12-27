"""
Recruitment module — members apply to a server's staff positions.

The server describes its positions (name, conditions, form, forum, roles).
Moddy posts one announcement listing them; a member picks a position, fills the
form on ``moddy.app/job/<server>/<position>/<member>`` and the application
opens a post in the position's forum, where recruiters accept or refuse it.

The pieces:

- ``core/recruitment/rules.py``            — limits, form, who may decide (pure)
- ``services/recruitment_service.py``      — announcement, submission, decision
- ``services/recruitment_actions.py``      — the two actions (apply, decide)
- ``utils/recruitment_views.py``           — every card, button and modal
- ``modules/configs/recruitment_config.py`` — the /config panel
- ``cogs/recruitment.py``                  — /recruitment and the retention purge

Not to be confused with ``member_applications`` (Discord's own "Apply to Join").
See docs/features/RECRUITMENT.md.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Literal, Optional

import discord
from pydantic import BaseModel, Field

from core.recruitment import requirements as conditions
from core.recruitment import rules
from utils.members import get_or_fetch_member
from modules import config_schema as cs
from modules.module_manager import EXTERNAL_DELETED, ModuleBase
from utils.bot_permissions import channel_map, channel_validation_error, role_assignment_error
from utils.emojis import PERSON_ADD
from utils.i18n import t

logger = logging.getLogger("moddy.modules.recruitment")

MODULE_ID = "recruitment"

PANEL_CHANNEL_TYPES = [discord.ChannelType.text, discord.ChannelType.news]
FORUM_CHANNEL_TYPES = [discord.ChannelType.forum]
PANEL_PERMISSIONS = ["view_channel", "send_messages"]
FORUM_PERMISSIONS = ["view_channel", "send_messages", "send_messages_in_threads"]


class RecruitmentQuestion(BaseModel):
    model_config = {"extra": "allow"}

    label: str = Field(..., min_length=1, max_length=rules.MAX_QUESTION,
                       description="The question, shown to the candidate.")
    type: Literal[rules.QUESTION_TYPES] = Field(
        rules.DEFAULT_QUESTION_TYPE, description="Kind of answer expected.")
    required: bool = Field(True, description="Whether an answer is mandatory.")
    help: str = Field("", max_length=rules.MAX_HELP, description="Help shown under the question.")
    choices: List[str] = Field(
        default_factory=list, max_length=rules.MAX_CHOICES,
        description="Choices of a choice question.")
    format: Optional[str] = Field(None, description=(
        "text: long / short; choice: single / multiple; date: date / time / datetime."))
    min: Optional[int] = Field(None, description=(
        "text: characters at least; number: lowest value; multiple choice: how many at least."))
    max: Optional[int] = Field(None, description=(
        "number: highest value; multiple choice: how many at most; scale: last step (3 to 10)."))
    low: str = Field("", max_length=rules.MAX_SCALE_LABEL, description="Label of a scale's start.")
    high: str = Field("", max_length=rules.MAX_SCALE_LABEL, description="Label of a scale's end.")


class RecruitmentSection(BaseModel):
    model_config = {"extra": "allow"}

    title: str = Field(..., min_length=1, max_length=rules.MAX_SECTION_TITLE,
                       description="Title of this step of the form.")
    description: str = Field("", max_length=rules.MAX_SECTION_DESCRIPTION,
                             description="Explanation shown above its questions.")
    questions: List[RecruitmentQuestion] = Field(
        default_factory=list, max_length=rules.MAX_QUESTIONS,
        description="Questions of this step, in order.")


class RecruitmentRequirement(BaseModel):
    model_config = {"extra": "allow"}

    id: str = Field("", max_length=10, description="Stable id of the condition (r_xxxxxxxx).")
    type: Literal[conditions.TYPES] = Field(..., description="What is checked.")
    strict: bool = Field(True, description="Whether it blocks the application when unmet.")
    text: str = Field("", max_length=conditions.MAX_TEXT, description="Text of a custom condition.")
    min: Optional[int] = Field(None, description="Level, balance, days or invites required.")
    days: Optional[int] = Field(None, description="Period of no_sanction (0 = ever) or cooldown.")
    role_ids: List[cs.Snowflake] = Field(default_factory=list, max_length=conditions.MAX_ROLES,
                                         description="Roles of role / not_role.")


class RecruitmentPosition(BaseModel):
    model_config = {"extra": "allow"}

    id: str = Field(..., max_length=10, description="Stable id of the position (p_xxxxxxxx).")
    slug: str = Field("", max_length=rules.MAX_SLUG, json_schema_extra=cs.READ_ONLY,
                      description="Name used in the application link.")
    name: str = Field(..., min_length=1, max_length=rules.MAX_NAME,
                      description="Name of the position.")
    description: str = Field("", max_length=rules.MAX_DESCRIPTION,
                             description="Short description shown on the announcement.")
    requirements: List[RecruitmentRequirement] = Field(
        default_factory=list, max_length=conditions.MAX_REQUIREMENTS,
        json_schema_extra=cs.FREE_TEXT, description="Conditions to apply.")
    grade_id: Optional[str] = Field(
        None, description="Grade of the staff hierarchy given when accepted (wins over the role).")
    closes_at: Optional[str] = Field(None, description="Automatic closing, ISO 8601 UTC.")
    auto_close: bool = Field(False, description="Close once every place is taken.")
    opened_at: Optional[str] = Field(None, json_schema_extra=cs.READ_ONLY,
                                     description="When the position last opened.")
    places: Optional[int] = Field(None, ge=1, le=rules.MAX_PLACES,
                                  description="Number of places, shown when set.")
    open: bool = Field(False, description="Whether members can apply.")
    listed: bool = Field(True, description="Whether it appears on the announcement.")
    forum_channel_id: Optional[cs.Snowflake] = Field(
        None, description="Forum where this position's applications are posted.")
    ping_role_ids: List[cs.Snowflake] = Field(
        default_factory=list, max_length=rules.MAX_ROLES,
        description="Roles mentioned on each new application.")
    reviewer_role_ids: List[cs.Snowflake] = Field(
        default_factory=list, max_length=rules.MAX_ROLES,
        description="Roles that accept or refuse the applications of this position.")
    accepted_role_id: Optional[cs.Snowflake] = Field(
        None, description="Role given to an accepted candidate.")
    sections: List[RecruitmentSection] = Field(
        default_factory=list, max_length=rules.MAX_SECTIONS, json_schema_extra=cs.FREE_TEXT,
        description="The application form of this position, one entry per step.")


class RecruitmentPanel(BaseModel):
    model_config = {"extra": "allow"}

    title: str = Field("", max_length=rules.MAX_PANEL_TITLE,
                       description="Title of the announcement (empty = default).")
    description: str = Field("", max_length=rules.MAX_PANEL_DESCRIPTION,
                             description="Text of the announcement.")
    color: Optional[int] = Field(None, ge=0, le=0xFFFFFF,
                                 description="Accent colour of the announcement.")
    image_url: Optional[str] = Field(None, max_length=rules.MAX_IMAGE_URL,
                                     description="https link of a picture shown on it.")
    style: Literal["buttons", "select"] = Field(
        "buttons", description="One button per position, or one menu.")
    button_label: str = Field("", max_length=rules.MAX_BUTTON_LABEL,
                              description="Text of the apply buttons (empty = default).")
    placeholder: str = Field("", max_length=rules.MAX_PLACEHOLDER,
                             description="Text of the position menu (empty = default).")


class RecruitmentConfig(BaseModel):
    """The stored ``guilds.data.modules.recruitment`` JSON."""

    model_config = {"extra": "allow"}

    channel_id: Optional[cs.Snowflake] = Field(
        None, description="Channel of the recruitment announcement.")
    panel: RecruitmentPanel = Field(
        default_factory=RecruitmentPanel, json_schema_extra=cs.FREE_TEXT,
        description="The announcement.")
    positions: List[RecruitmentPosition] = Field(
        default_factory=list, max_length=rules.MAX_POSITIONS,
        description="The positions, in display order.")
    admin_role_ids: List[cs.Snowflake] = Field(
        default_factory=list, max_length=rules.MAX_ADMIN_ROLES,
        description="Roles with every right on recruitment, besides Manage Server.")
    retention_days: Literal[0, 30, 90, 180, 365] = Field(
        rules.DEFAULT_RETENTION_DAYS,
        description="Days a decided application is kept (0 = for ever).")
    pending_days: Literal[0, 30, 60, 90, 180] = Field(
        rules.DEFAULT_PENDING_DAYS,
        description="Days before an application nobody decided is closed (0 = never).")


def may_hand_out(guild, member, role_id: int) -> bool:
    """``staff_role_above_you``: only a role strictly below your own can be set
    to be handed out."""
    if guild.owner_id == member.id:
        return True
    role = guild.get_role(role_id)
    perms = getattr(member, "guild_permissions", None)
    return bool(role is not None and perms and perms.manage_roles and member.top_role > role)


class RecruitmentModule(ModuleBase):
    """Staff applications, decided in a forum or on the dashboard."""

    MODULE_ID = MODULE_ID
    CONFIG_DELETABLE = True
    MODULE_NAME = "Recruitment"
    MODULE_DESCRIPTION = "Let members apply to your staff positions"
    MODULE_EMOJI = PERSON_ADD
    MODULE_ORDER = 24
    # Shown under the "Staff team" /config entry; works without any hierarchy.
    CONFIG_PARENT = "staff"
    CONFIG_SCHEMA = RecruitmentConfig
    # Giving the role of an accepted candidate needs Manage Roles, checked at
    # save time only for the servers that configure such a role.
    REQUIRED_BOT_PERMISSIONS: List[str] = []

    @classmethod
    def channel_requirements(cls, config):
        config = rules.normalize_config(config)
        pairs = [(config["channel_id"], PANEL_PERMISSIONS)]
        pairs += [(p["forum_channel_id"], FORUM_PERMISSIONS) for p in config["positions"]]
        return channel_map(*pairs)

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.settings: Dict[str, Any] = rules.default_config()

    async def authorize_change(self, previous, new, actor_id, locale) -> Optional[str]:
        """A newly chosen role or grade must be below whoever chooses it."""
        if actor_id is None:
            return None
        before = {p["id"]: p for p in rules.normalize_config(previous or {})["positions"]}
        chosen: List[tuple] = []
        for position in rules.normalize_config(new)["positions"]:
            old = before.get(position["id"]) or {}
            for key in ("accepted_role_id", "grade_id"):
                if position[key] and position[key] != old.get(key):
                    chosen.append((key, position[key]))
        if not chosen:
            return None
        guild = self.bot.get_guild(self.guild_id)
        member = guild and await get_or_fetch_member(guild, actor_id)
        if member is None:
            return t("modules.recruitment.errors.staff_role_above_you", locale=locale)
        staff = None
        for key, value in chosen:
            if key == "grade_id":
                staff = staff or await self.bot.module_manager.get_module_config(
                    self.guild_id, "staff") or {}
                value = next((int(g.get("role_id") or 0)
                              for ladder in staff.get("ladders") or []
                              for g in ladder.get("grades") or [] if g.get("id") == value), 0)
            if not may_hand_out(guild, member, value):
                return t("modules.recruitment.errors.staff_role_above_you", locale=locale)
        return None

    def get_default_config(self) -> Dict[str, Any]:
        return rules.default_config()

    def config_for_schema(self, stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        return rules.normalize_config(stored)

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        try:
            self.config = config_data
            self.settings = rules.normalize_config(config_data)
            self.enabled = bool(self.settings["positions"])
            return True
        except Exception as e:
            logger.error(f"Error loading recruitment config: {e}", exc_info=True)
            return False

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        locale = await self._locale()

        def error(key: str, **kwargs) -> tuple[bool, str]:
            return False, t(f"modules.recruitment.errors.{key}", locale=locale, **kwargs)

        if len(config_data.get("positions") or []) > rules.MAX_POSITIONS:
            return error("too_many_positions", max=rules.MAX_POSITIONS)
        image = (config_data.get("panel") or {}).get("image_url")
        if image and not rules.valid_image_url(image):
            return error("image_url")
        config = rules.normalize_config(config_data)
        for position in config["positions"]:
            problem = rules.position_problem(position) if position["open"] else None
            if problem:
                return error(problem, position=position["name"])

        guild = self.bot.get_guild(self.guild_id) if self.bot else None
        if guild is None:
            return True, None

        if config["channel_id"]:
            channel = guild.get_channel(config["channel_id"])
            if channel is None:
                return error("channel_not_found")
            if channel.type not in PANEL_CHANNEL_TYPES:
                return error("channel_type")
            problem = channel_validation_error(channel, guild, PANEL_PERMISSIONS, locale)
            if problem:
                return False, problem

        previous = {p["id"]: p for p in self.settings.get("positions") or []}
        for position in config["positions"]:
            forum_id = position["forum_channel_id"]
            # A forum deleted on Discord must not block the save of the others:
            # only an open position, or a forum just chosen, has to be there.
            changed = previous.get(position["id"], {}).get("forum_channel_id") != forum_id
            if forum_id and (position["open"] or changed):
                forum = guild.get_channel(forum_id)
                if forum is None:
                    return error("forum_not_found", position=position["name"])
                if not isinstance(forum, discord.ForumChannel):
                    return error("forum_type", position=position["name"])
                problem = channel_validation_error(forum, guild, FORUM_PERMISSIONS, locale)
                if problem:
                    return False, problem

        roles = [guild.get_role(p["accepted_role_id"]) for p in config["positions"]
                 if p["accepted_role_id"] and p["open"]]
        roles = [r for r in roles if r is not None]
        if roles:
            me = guild.me
            if me is not None and not me.guild_permissions.manage_roles:
                return error("manage_roles")
            problem = role_assignment_error(guild, roles, locale)
            if problem:
                return False, problem

        everyone = guild.id
        lists = [config["admin_role_ids"]]
        for position in config["positions"]:
            lists += [position["reviewer_role_ids"], position["ping_role_ids"]]
        if any(everyone in ids for ids in lists):
            return error("everyone_role")
        return True, None

    # ----------------------------------------------------- the announcement

    async def refresh_announcement(self) -> str:
        from services.recruitment_service import get_service

        return await get_service(self.bot).publish_announcement(self.guild_id)

    async def on_state_change(self, old: str, new: str) -> None:
        """Paused: every position reads as closed. Resumed: they open again."""
        await self.refresh_announcement()

    async def after_config_change(self, previous: Optional[Dict[str, Any]]) -> None:
        await self.refresh_announcement()

    async def on_external_config_change(self, action: str) -> Dict[str, Any]:
        """The dashboard saved (or deleted) the config: redraw the announcement."""
        if action == EXTERNAL_DELETED:
            from services.recruitment_service import get_service

            await get_service(self.bot).remove_announcement(self.guild_id)
            return {"panel": "deleted"}
        return {"panel": await self.refresh_announcement()}

    @classmethod
    async def before_config_delete(cls, bot, guild_id: int) -> None:
        from services.recruitment_service import get_service

        await get_service(bot).remove_announcement(guild_id)

    async def _locale(self) -> str:
        from utils.guild_language import guild_locale
        return await guild_locale(self.bot, self.guild_id)
