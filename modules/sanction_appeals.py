"""
Sanction Appeals module — a sanctioned member asks for the sanction to be lifted.

When the module is configured, the DM a member receives after a manual
sanction (``/ban``, ``!ban``, the dashboard) carries an **Appeal** button. It
opens the server's own form (up to five sections of five questions, one modal
each), shows a summary to check, then posts the appeal in a forum channel
where the staff discuss it and decide: accepting revokes the case (which lifts
the ban and sends an invite back), refusing tells the member why and when they
may ask again.

The pieces:

- ``services/sanction_appeal_service.py`` — eligibility, submission, decision
- ``services/sanction_appeal_actions.py`` — the two actions (submit, decide)
- ``utils/sanction_appeal_views.py``      — every card, button and modal
- ``modules/configs/sanction_appeals_config.py`` — the /config panel
- ``cogs/sanction_appeals.py``            — "you may appeal again" reminders

The automod has its own appeals (``services/appeal_service.py``) and does not
go through this module. See docs/features/SANCTION_APPEALS.md.
"""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Annotated, Any, Dict, List, Literal, Optional

import discord
from pydantic import BaseModel, Field, StringConstraints

from modules import config_schema as cs
from modules.module_manager import ModuleBase
from utils.bot_permissions import channel_map, channel_validation_error
from utils.emojis import BALANCE
from utils.i18n import t

logger = logging.getLogger("moddy.modules.sanction_appeals")

MODULE_ID = "sanction_appeals"

#: One modal per section, and a modal holds five text inputs.
MAX_SECTIONS = 5
MAX_QUESTIONS = 5
MAX_TITLE_LENGTH = 45       # a modal title
MAX_QUESTION_LENGTH = 100   # a Label description, so it is always shown whole
MAX_ANSWER_LENGTH = 1000
MAX_REVIEWER_ROLES = 10
MAX_PING_ROLES = 5
#: The sanctions a member may appeal. A temporary ban is a ban.
SANCTION_TYPES = ("ban", "mute", "warn")
DEFAULT_SANCTION_TYPES = ("ban",)
#: After a refusal, how long before the same sanction can be appealed again.
COOLDOWN = timedelta(days=30)

CHANNEL_TYPES = [discord.ChannelType.forum]
CHANNEL_PERMISSIONS = ["view_channel", "send_messages", "send_messages_in_threads"]


def normalize_questions(raw: Any) -> List[str]:
    """Clean a question list (or one question per line): trimmed, capped."""
    if isinstance(raw, str):
        raw = raw.splitlines()
    if not isinstance(raw, list):
        return []
    questions = [" ".join(str(q).split())[:MAX_QUESTION_LENGTH] for q in raw]
    return [q for q in questions if q][:MAX_QUESTIONS]


def normalize_sections(raw: Any) -> List[Dict[str, Any]]:
    """The stored sections, without the empty ones and capped."""
    sections: List[Dict[str, Any]] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        title = " ".join(str(item.get("title") or "").split())[:MAX_TITLE_LENGTH]
        questions = normalize_questions(item.get("questions"))
        if title and questions:
            sections.append({"title": title, "questions": questions})
    return sections[:MAX_SECTIONS]


def normalize_types(raw: Any) -> List[str]:
    chosen = [v for v in SANCTION_TYPES if isinstance(raw, list) and v in raw]
    return chosen or list(DEFAULT_SANCTION_TYPES)


def _ids(raw: Any, cap: int) -> List[int]:
    if not isinstance(raw, list):
        return []
    return [int(v) for v in raw if str(v).isdigit()][:cap]


Question = Annotated[str, StringConstraints(min_length=1, max_length=MAX_QUESTION_LENGTH)]


class AppealSection(BaseModel):
    model_config = {"extra": "allow"}

    title: str = Field(..., min_length=1, max_length=MAX_TITLE_LENGTH,
                       description="Title of this step of the form (shown to the member).")
    questions: List[Question] = Field(
        ..., min_length=1, max_length=MAX_QUESTIONS,
        description="Questions of this step, answered in one pop-up (shown to the member).")


class SanctionAppealsConfig(BaseModel):
    """The stored ``guilds.data.modules.sanction_appeals`` JSON."""

    model_config = {"extra": "allow"}

    forum_channel_id: Optional[cs.Snowflake] = Field(
        None, description="Forum channel where appeals are posted and decided.")
    sections: List[AppealSection] = Field(
        default_factory=list, max_length=MAX_SECTIONS, json_schema_extra=cs.FREE_TEXT,
        description="The appeal form, one entry per step.")
    reviewer_role_ids: List[cs.Snowflake] = Field(
        default_factory=list, max_length=MAX_REVIEWER_ROLES,
        description="Roles allowed to accept or refuse, besides members with Ban Members.")
    ping_role_ids: List[cs.Snowflake] = Field(
        default_factory=list, max_length=MAX_PING_ROLES,
        description="Roles mentioned on each new appeal.")
    sanction_types: List[Literal["ban", "mute", "warn"]] = Field(
        default_factory=lambda: list(DEFAULT_SANCTION_TYPES), min_length=1,
        description="Which sanctions a member may appeal.")


class SanctionAppealsModule(ModuleBase):
    """Appeals of manual sanctions, decided in a forum."""

    MODULE_ID = MODULE_ID
    CONFIG_DELETABLE = True
    MODULE_NAME = "Sanction Appeals"
    MODULE_DESCRIPTION = "Let sanctioned members ask for their sanction to be lifted"
    MODULE_EMOJI = BALANCE
    MODULE_ORDER = 23
    CONFIG_SCHEMA = SanctionAppealsConfig
    # Accepting a ban appeal unbans. A server that also lets members appeal a
    # timeout needs Moderate Members, checked at save time.
    REQUIRED_BOT_PERMISSIONS = ["ban_members"]

    @classmethod
    def channel_requirements(cls, config):
        return channel_map((config.get("forum_channel_id"), CHANNEL_PERMISSIONS))

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.forum_channel_id: Optional[int] = None
        self.sections: List[Dict[str, Any]] = []
        self.reviewer_role_ids: List[int] = []
        self.ping_role_ids: List[int] = []
        self.sanction_types: List[str] = list(DEFAULT_SANCTION_TYPES)

    def get_default_config(self) -> Dict[str, Any]:
        # Configured = active, like Member Applications: no "enabled" flag.
        return {
            "forum_channel_id": None,
            "sections": [],
            "reviewer_role_ids": [],
            "ping_role_ids": [],
            "sanction_types": list(DEFAULT_SANCTION_TYPES),
        }

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        try:
            self.config = config_data
            forum = config_data.get("forum_channel_id")
            self.forum_channel_id = int(forum) if str(forum or "").isdigit() else None
            self.sections = normalize_sections(config_data.get("sections"))
            self.reviewer_role_ids = _ids(config_data.get("reviewer_role_ids"), MAX_REVIEWER_ROLES)
            self.ping_role_ids = _ids(config_data.get("ping_role_ids"), MAX_PING_ROLES)
            self.sanction_types = normalize_types(config_data.get("sanction_types"))
            self.enabled = self.forum_channel_id is not None and bool(self.sections)
            return True
        except Exception as e:
            logger.error(f"Error loading sanction_appeals config: {e}", exc_info=True)
            return False

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        locale = await self._locale()

        def error(key: str, **kwargs) -> tuple[bool, str]:
            return False, t(f"modules.sanction_appeals.errors.{key}", locale=locale, **kwargs)

        if not config_data.get("forum_channel_id"):
            return error("forum_required")
        sections = config_data.get("sections") or []
        if not normalize_sections(sections):
            return error("form_required")
        if len(sections) > MAX_SECTIONS:
            return error("too_many_sections", max=MAX_SECTIONS)
        if len(config_data.get("reviewer_role_ids") or []) > MAX_REVIEWER_ROLES:
            return error("too_many_roles", max=MAX_REVIEWER_ROLES)
        if len(config_data.get("ping_role_ids") or []) > MAX_PING_ROLES:
            return error("too_many_roles", max=MAX_PING_ROLES)

        guild = self.bot.get_guild(self.guild_id) if self.bot else None
        if guild is None:
            return True, None

        channel = guild.get_channel(int(config_data["forum_channel_id"]))
        if channel is None:
            return error("forum_not_found")
        if not isinstance(channel, discord.ForumChannel):
            return error("forum_type")
        permission_error = channel_validation_error(channel, guild, CHANNEL_PERMISSIONS, locale)
        if permission_error:
            return False, permission_error
        if "mute" in normalize_types(config_data.get("sanction_types")):
            me = guild.me
            if me is not None and not me.guild_permissions.moderate_members:
                return error("moderate_members")
        return True, None

    def can_decide(self, member: Any) -> bool:
        """Ban Members, or one of the reviewer roles the server chose."""
        perms = getattr(member, "guild_permissions", None)
        if perms is not None and (perms.administrator or perms.ban_members):
            return True
        role_ids = {role.id for role in getattr(member, "roles", []) or []}
        return bool(role_ids & set(self.reviewer_role_ids))

    async def _locale(self) -> str:
        """Server language — the forum post is read by the whole staff."""
        from utils.guild_language import guild_locale
        return await guild_locale(self.bot, self.guild_id)
