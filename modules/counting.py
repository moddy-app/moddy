"""
Counting module — members count in one channel, one number each, in turn.

The game of Manage ("Infini"): a right number is deleted and posted again by
Moddy under the member's name, everything else is deleted. On top of it: a gain
in Levels / Economy per right number, a goal for the server and a role for the
member who counted the most last week.

The pieces:

- ``core/counting/rules.py``        — stored config and what a number is worth
- ``db/repositories/counting.py``   — the count, the scores, the weeks
- ``services/counting_actions.py``  — read the board, set the count
- ``cogs/counting.py``              — ``/counting`` and the message listeners
- ``utils/counting_views.py``       — the cards
- ``modules/configs/counting_config.py`` — the /config panel

See docs/features/COUNTING.md.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

import discord
from pydantic import BaseModel, ConfigDict, Field

from core.activity.service import ActivityEvent
from core.counting import rules as core
from modules.config_schema import Snowflake
from modules.module_manager import ModuleBase
from utils.bot_permissions import (
    channel_map,
    channel_validation_error,
    role_assignment_error,
    role_assignment_problem,
)
from utils.counting_views import count_view, week_winner_view
from utils.emojis import NUMBERS
from utils.i18n import t

logger = logging.getLogger("moddy.modules.counting")

MODULE_ID = "counting"

#: What the counting channel needs: post the numbers, delete the messages.
CHANNEL_PERMISSIONS = ["view_channel", "send_messages", "manage_messages"]

#: One server counts one message at a time: two numbers sent together must not
#: both be "the next one". Module level: a config reload keeps the same lock.
_LOCKS: Dict[int, asyncio.Lock] = {}


class Milestone(BaseModel):
    model_config = ConfigDict(extra="allow")

    count: int = Field(..., ge=1, le=core.MAX_MILESTONE,
                       description="Right numbers a member must have counted.")
    role_id: Snowflake = Field(..., description="Role given when they reach it.")


class CountingSchema(BaseModel):
    """The stored config, for the dashboard and the shades."""

    model_config = ConfigDict(extra="allow")

    channel_id: Optional[Snowflake] = Field(None, description="Channel members count in.")
    milestones: List[Milestone] = Field(
        default_factory=list, max_length=core.MAX_MILESTONES,
        description="Roles given to the members who counted enough numbers.")
    goal: Optional[int] = Field(
        None, ge=1, le=core.MAX_COUNT,
        description="Number the server aims for, shown with its progress and announced.")
    weekly_role_id: Optional[Snowflake] = Field(
        None, description=("Role held by the member who counted the most last week "
                           "(Monday to Sunday, UTC)."))


class CountingModule(ModuleBase):
    MODULE_ID = MODULE_ID
    MODULE_NAME = "Counting"
    MODULE_DESCRIPTION = "Members count together in one channel, one number each"
    MODULE_EMOJI = NUMBERS
    MODULE_ORDER = 91
    CONFIG_SCHEMA = CountingSchema
    CONFIG_DELETABLE = True
    # Manage Roles (milestone roles) is checked by validate_config, only when
    # the config gives a role; Manage Messages is a channel permission.
    REQUIRED_BOT_PERMISSIONS: List[str] = []

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.settings: Dict[str, Any] = core.default_config()

    def get_default_config(self) -> Dict[str, Any]:
        return core.default_config()

    def config_for_schema(self, stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        merged = dict(stored or {})
        merged.pop("state", None)
        merged.pop("app", None)
        merged.update(core.normalize(stored))
        return merged

    @classmethod
    def channel_requirements(cls, config: Dict[str, Any]) -> Dict[int, List[str]]:
        settings = core.normalize(config)
        return channel_map((settings["channel_id"], CHANNEL_PERMISSIONS))

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        self.config = config_data or {}
        self.settings = core.normalize(self.config)
        self.enabled = self.settings["channel_id"] is not None
        return True

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        from utils.guild_language import guild_locale

        locale = await guild_locale(self.bot, self.guild_id)
        settings = core.normalize(config_data)

        def refuse(key: str, **values):
            return False, t(f"modules.counting.errors.{key}", locale=locale, **values)

        if settings["channel_id"] is None:
            return refuse("channel_required")
        raw = config_data.get("milestones") or []
        if not isinstance(raw, list):
            return refuse("invalid")
        if len(raw) > core.MAX_MILESTONES:
            return refuse("too_many_milestones", max=core.MAX_MILESTONES)
        if len(settings["milestones"]) != len(raw):
            # A malformed entry, or two roles for the same number.
            return refuse("milestone_duplicate")

        guild = self.bot.get_guild(self.guild_id) if self.bot else None
        if guild is None:
            return refuse("guild_not_found")
        channel = guild.get_channel(settings["channel_id"])
        if not isinstance(channel, discord.TextChannel):
            return refuse("channel_type")
        error = channel_validation_error(channel, guild, CHANNEL_PERMISSIONS, locale)
        if error:
            return False, error

        weekly = settings["weekly_role_id"]
        # Taken back every Monday: it cannot also be a role earned for good.
        if weekly and weekly in {m["role_id"] for m in settings["milestones"]}:
            return refuse("weekly_role_milestone")

        # A deleted role gives nothing and blocks nothing: the panel shows it.
        wanted = [m["role_id"] for m in settings["milestones"]] + ([weekly] if weekly else [])
        roles = [r for r in dict.fromkeys(wanted) if guild.get_role(r)]
        if roles:
            if guild.me is not None and not guild.me.guild_permissions.manage_roles:
                return refuse("manage_roles")
            error = role_assignment_error(guild, roles, locale)
            if error:
                return False, error
        return True, None

    # ----------------------------------------------------------------- #
    # The game
    # ----------------------------------------------------------------- #

    def _is_counting(self, channel_id: int) -> bool:
        return self.enabled and channel_id == self.settings["channel_id"]

    def _lock(self) -> asyncio.Lock:
        return _LOCKS.setdefault(self.guild_id, asyncio.Lock())

    async def on_message(self, message: discord.Message) -> None:
        if not self._is_counting(message.channel.id) or message.author.bot \
                or message.webhook_id is not None \
                or message.type not in (discord.MessageType.default, discord.MessageType.reply):
            return
        commands = getattr(self.bot, "text_commands", None)
        if commands is not None and await commands.is_command(message):
            return   # "!counting" answers, and its line is not a wrong number
        number = core.parse_number(message.content)
        if number is None:
            await self._delete(message)
            return

        from utils.guild_language import guild_locale

        db = self.bot.db.counting
        mine = posted = None
        # The number is posted under the lock too: the channel reads in order.
        async with self._lock():
            state = await db.state(self.guild_id)
            if core.is_next(state["current"], state["last_user_id"],
                            message.author.id, number):
                mine = await db.count(self.guild_id, message.author.id, number,
                                      core.week_start())
                posted = await self._post(message.channel, count_view(
                    await guild_locale(self.bot, self.guild_id),
                    user_id=message.author.id, number=number, goal=self.settings["goal"]))

        if mine is None:
            await self._delete(message)
            return
        if posted:   # not posted: the member's message stays, it is the number
            await self._delete(message)
        await self._reward(message.author, mine)
        await self._gain(message)

    def _log_service(self) -> Any:
        get_cog = getattr(self.bot, "get_cog", None)
        cog = get_cog("ServerLogs") if get_cog else None
        return getattr(cog, "service", None)

    async def _delete(self, message: discord.Message) -> None:
        """Delete a message of the channel. The server logs stay quiet: every
        number would otherwise be one "message deleted" entry."""
        logs = self._log_service()
        if logs is not None:
            logs.mute_deletions([message.id])
        try:
            await message.delete()
        except discord.NotFound:
            pass
        except discord.HTTPException as exc:
            if logs is not None:
                logs.unmute_deletions([message.id])
            logger.info("Counting message not deleted in %s: %s", self.guild_id, exc)

    async def _post(self, channel: Any, view: discord.ui.LayoutView) -> bool:
        try:
            await channel.send(view=view, allowed_mentions=discord.AllowedMentions.none())
        except discord.HTTPException as exc:
            logger.info("Counting number not posted in %s: %s", self.guild_id, exc)
            return False
        return True

    async def _reward(self, member: Any, count: int) -> None:
        """The role of the milestone the member has just reached."""
        role_id = next((m["role_id"] for m in self.settings["milestones"]
                        if m["count"] == count), None)
        guild = getattr(member, "guild", None)
        if role_id is None or guild is None or guild.me is None \
                or not guild.me.guild_permissions.manage_roles \
                or role_assignment_problem(guild, role_id) is not None:
            return
        try:
            await member.add_roles(guild.get_role(role_id), reason="Moddy Counting")
        except discord.HTTPException as exc:
            logger.info("Counting role not given to %s in %s: %s", member.id, guild.id, exc)

    async def _gain(self, message: discord.Message) -> None:
        """What Levels and Economy give for a right number. The message is not
        passed on: it is deleted, nothing can react to it."""
        activity = getattr(self.bot, "activity_rewards", None)
        guild = getattr(message.author, "guild", None)
        if activity is not None and guild is not None:
            await activity.emit(ActivityEvent("counting", guild, message.author,
                                              channel=message.channel))

    # ----------------------------------------------------------------- #
    # The week
    # ----------------------------------------------------------------- #

    async def award_week(self, moment: Optional[datetime] = None) -> None:
        """Give last week's best counter the weekly role, once per week.

        Nothing is claimed while the role cannot be given: the next pass of the
        sweeper tries again, for instance after the hierarchy is fixed.
        """
        from utils.members import get_or_fetch_member

        role_id = self.settings["weekly_role_id"]
        guild = self.bot.get_guild(self.guild_id)
        if not self.enabled or role_id is None or guild is None or guild.me is None:
            return
        db = self.bot.db.counting
        week = core.week_start(moment)
        state = await db.state(self.guild_id)
        if state["week_awarded"] is not None and state["week_awarded"] >= week:
            return
        if not guild.me.guild_permissions.manage_roles \
                or role_assignment_problem(guild, role_id) is not None:
            return

        winner, count = None, 0
        for row in await db.week_top(self.guild_id, week - timedelta(days=7), limit=5):
            member = await get_or_fetch_member(guild, row["user_id"])
            if member is not None and not member.bot:
                winner, count = member, row["count"]
                break
        if not await db.claim_week(self.guild_id, week, winner.id if winner else None):
            return

        role = guild.get_role(role_id)
        previous_id = state["week_winner_id"]
        if previous_id and (winner is None or winner.id != previous_id):
            previous = await get_or_fetch_member(guild, previous_id)
            if previous is not None:
                try:
                    await previous.remove_roles(role, reason="Moddy Counting: new week")
                except discord.HTTPException as exc:
                    logger.info("Weekly role not removed in %s: %s", guild.id, exc)
        if winner is None:
            return
        given = True
        try:
            await winner.add_roles(role, reason="Moddy Counting: best of the week")
        except discord.HTTPException as exc:
            given = False   # announced without the role: never confirm a refusal
            logger.info("Weekly role not given in %s: %s", guild.id, exc)
        channel = guild.get_channel(self.settings["channel_id"])
        if channel is not None:
            from utils.guild_language import guild_locale

            await self._post(channel, week_winner_view(
                await guild_locale(self.bot, guild), user_id=winner.id, count=count,
                role_id=role_id if given else None))
