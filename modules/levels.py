"""
Levels module: members earn XP by being active, XP gives levels, levels give roles.

It answers one question, "how active are you here?". XP is never spent.

- what earns XP: ``core/activity/`` (shared with any other reward module), received
  through :meth:`LevelsModule.on_activity`;
- the levels the admins create: ``core/levels/scale.py``; the XP: ``bot.db.levels``;
- commands: ``cogs/levels.py`` through ``services/levels_actions.py``;
- ``/config`` screens: ``modules/configs/levels_config.py``.

See docs/features/LEVELS.md for the stored config.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Literal, Optional, Set, Tuple

import discord
from discord import ui
from pydantic import BaseModel, Field

from core.managemigration.guard import is_importing
from core.activity import sources as src
from core.activity.service import ActivityEvent, LevelUp, is_excluded
from config import COLORS
from core.levels.scale import EXAMPLE, XP_CEILING, Scale
from core.levels.reactions import name_for
from modules.config_schema import FREE_TEXT, Snowflake
from modules.module_manager import ModuleBase, STATE_ACTIVE, STATE_PAUSED
from notifications.models import ContentAuthor, NotificationContent, NotificationSource
from utils.bot_permissions import (
    can_act_in, channel_map, channel_validation_error, role_assignment_error,
    role_assignment_problem,
)
from utils.emojis import LEADERBOARD
from utils.i18n import t

logger = logging.getLogger("moddy.modules.levels")

MODULE_ID = "levels"

ANNOUNCE_MODES = ("same", "channel", "dm", "reaction")
DECAY_UNITS = ("xp", "percent")
ANNOUNCE_PERMISSIONS = ["view_channel", "send_messages"]
REACTION_PERMISSIONS = ["view_channel", "read_message_history", "add_reactions"]

MAX_LEVELS = 100
MAX_LEVEL_ROLES = 5
MAX_LEVEL_NAME = 32
MAX_MULTIPLIERS = 10
MAX_EXCLUDED = 25
MAX_MESSAGE_LENGTH = 1000
MIN_MULTIPLIER, MAX_MULTIPLIER = 1.1, 10.0
MAX_DECAY_XP = 100_000
#: Members who lose XP in one pass and one server; the rest waits for the next.
DECAY_BATCH = 500

PLACEHOLDERS = ("{user}", "{username}", "{level}", "{level_name}", "{xp}", "{server}")

#: XP given out of the box. Reactions and invitations are the easiest to farm:
#: the server turns them on itself.
DEFAULT_AMOUNTS = {
    "message": {"min": 10, "max": 20},
    "voice": {"min": 5, "max": 10},
    "boost": {"amount": 500},
    "bump": {"amount": 100},
    "starboard": {"amount": 100},
}


# --------------------------------------------------------------------------- #
# Stored config
# --------------------------------------------------------------------------- #

#: What is behind the level card, how dark, and what may be hidden on it.
CARD_BACKGROUNDS = ("avatar", "color", "image")
CARD_SHADES = ("light", "medium", "strong")
CARD_PARTS = ("username", "rank", "total_xp")


class SourceSettings(BaseModel):
    model_config = {"extra": "allow"}

    min: Optional[int] = Field(None, ge=0, le=src.MAX_AMOUNT, description=(
        "message / voice: least XP given (voice: per minute)."))
    max: Optional[int] = Field(None, ge=0, le=src.MAX_AMOUNT, description=(
        "message / voice: most XP given (voice: per minute). 0 = off."))
    amount: Optional[int] = Field(None, ge=0, le=src.MAX_AMOUNT, description=(
        "Other sources: XP given each time. 0 = off."))
    cooldown: Optional[int] = Field(None, ge=0, le=86_400, description=(
        "message / reaction: seconds before the same member earns again."))
    stay_days: Optional[int] = Field(None, ge=1, le=60, description=(
        "invite: days the invited member must stay."))
    account_days: Optional[int] = Field(None, ge=0, le=365, description=(
        "invite: minimum age in days of the invited account."))
    renew_days: Optional[int] = Field(None, ge=1, le=365, description=(
        "boost: days before boosting again gives XP again."))


class Level(BaseModel):
    xp: int = Field(ge=1, le=XP_CEILING, description=(
        "Total XP at which the level starts. Two levels never start at the same XP."))
    name: Optional[str] = Field(
        None, max_length=MAX_LEVEL_NAME, json_schema_extra=FREE_TEXT, description=(
            "Name of the level, shown next to its number; null = only the number."))
    role_ids: List[Snowflake] = Field(
        default_factory=list, max_length=MAX_LEVEL_ROLES,
        description="Roles given to members who reach the level; may be empty.")


class Multiplier(BaseModel):
    role_id: Snowflake = Field(description="Members with this role earn more XP.")
    multiplier: float = Field(ge=MIN_MULTIPLIER, le=MAX_MULTIPLIER,
                              description="XP multiplier. Only the best one applies.")


class LevelsConfig(BaseModel):
    """``guilds.data.modules.levels``."""

    model_config = {"extra": "allow"}

    sources: Dict[Literal[tuple(src.SOURCES)], SourceSettings] = Field(
        default_factory=dict, description="What earns XP, per source, and how much.")
    announce: List[Literal[ANNOUNCE_MODES]] = Field(
        default_factory=lambda: ["same"], description=(
            "How a level-up is announced, any combination: 'same' = a message where it "
            "happened, 'channel' = a message in announce_channel_id, 'dm' = a private message "
            "to the member, 'reaction' = a reaction on the message that earned the XP. "
            "Empty = not announced."))
    announce_channel_id: Optional[Snowflake] = Field(
        None, description="Channel of the level-up messages when announce has 'channel'.")
    announce_message: Optional[str] = Field(
        None, max_length=MAX_MESSAGE_LENGTH, json_schema_extra=FREE_TEXT, description=(
            "The level-up message; null = Moddy's own, in the server language. "
            "Placeholders: " + ", ".join(PLACEHOLDERS)))
    announce_card: bool = Field(False, description=(
        "Add the member's level card (the picture of /level) to the level-up message."))
    card_background: Literal[CARD_BACKGROUNDS] = Field("avatar", description=(
        "Background of the level card: 'avatar' = the member's avatar, blurred; 'color' = "
        "the card colour alone; 'image' = the picture the server uploaded in /config."))
    card_shade: Literal[CARD_SHADES] = Field("medium", description=(
        "How much the server's picture is darkened behind the texts."))
    card_color: Optional[int] = Field(None, ge=0, le=0xFFFFFF, description=(
        "Colour of the level card (ring, level); null = each member's role colour, "
        "else a colour of the picture."))
    card_show: List[Literal[CARD_PARTS]] = Field(
        default_factory=lambda: list(CARD_PARTS), description=(
            "What the level card shows besides the name, the level and the progress."))
    levels: List[Level] = Field(default_factory=list, max_length=MAX_LEVELS, description=(
        "The levels the server created. They are numbered from the lowest XP: the first "
        "one is level 1. Empty = members earn XP but no level."))
    rewards_stack: bool = Field(True, description=(
        "true: members keep the roles of every level they reached; false: only those of the "
        "highest level that gives some."))
    rewards_removed_on_drop: bool = Field(False, description=(
        "Take the roles of a level back when the member falls under it."))
    multipliers: List[Multiplier] = Field(default_factory=list, max_length=MAX_MULTIPLIERS,
                                          description="Roles that earn more XP.")
    excluded_channel_ids: List[Snowflake] = Field(
        default_factory=list, max_length=MAX_EXCLUDED,
        description="Channels and categories where nothing earns XP.")
    excluded_role_ids: List[Snowflake] = Field(
        default_factory=list, max_length=MAX_EXCLUDED,
        description="Roles whose members earn no XP.")
    reset_on_leave: bool = Field(False, description="Delete the XP of a member who leaves.")
    decay_enabled: bool = Field(False, description="Inactive members lose XP every day.")
    decay_after_days: int = Field(14, ge=1, le=365, description=(
        "Days without writing or talking before the loss starts."))
    decay_unit: Literal[DECAY_UNITS] = Field(
        "xp", description="decay_amount is a number of XP or a percentage of the XP.")
    decay_amount: int = Field(50, ge=1, le=MAX_DECAY_XP, description="Lost per day.")
    decay_floor_level: int = Field(0, ge=0, le=MAX_LEVELS, description=(
        "Inactivity never takes a member under this level."))


def _ids(raw: Any, limit: int) -> List[int]:
    found: Dict[int, None] = {}
    for value in raw if isinstance(raw, list) else []:
        if str(value).isdigit() and int(value):
            found.setdefault(int(value))
    return list(found)[:limit]


def _number(value: Any, default, low, high, kind=int):
    if isinstance(value, bool):
        return default
    try:
        return max(low, min(high, kind(value)))
    except (TypeError, ValueError, OverflowError):
        return default


def normalize_config(stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """The complete config, whatever is stored (absent keys = defaults)."""
    raw = dict(stored or {})

    for gone in ("rewards", "max_level"):   # from when levels followed a formula
        raw.pop(gone, None)

    # One level per XP, one multiplier per role, always in display order.
    levels: Dict[int, Dict[str, Any]] = {}
    for item in raw.get("levels") if isinstance(raw.get("levels"), list) else []:
        if isinstance(item, dict):
            xp = item.get("xp")
            if isinstance(xp, int) and not isinstance(xp, bool) and 1 <= xp <= XP_CEILING:
                name = item.get("name")
                name = " ".join(name.split())[:MAX_LEVEL_NAME] if isinstance(name, str) else ""
                levels[xp] = {"xp": xp, "name": name or None,
                              "role_ids": _ids(item.get("role_ids"), MAX_LEVEL_ROLES)}
    multipliers: Dict[int, float] = {}
    for item in raw.get("multipliers") if isinstance(raw.get("multipliers"), list) else []:
        if isinstance(item, dict):
            role = _ids([item.get("role_id")], 1)
            if role:
                multipliers[role[0]] = round(_number(
                    item.get("multiplier"), MIN_MULTIPLIER, MIN_MULTIPLIER, MAX_MULTIPLIER,
                    float), 2)

    message = raw.get("announce_message")
    message = message.strip()[:MAX_MESSAGE_LENGTH] if isinstance(message, str) else ""
    unit = raw.get("decay_unit") if raw.get("decay_unit") in DECAY_UNITS else "xp"
    return {
        **raw,
        "sources": src.normalize(raw.get("sources"), DEFAULT_AMOUNTS),
        "announce": [mode for mode in ANNOUNCE_MODES if mode in raw["announce"]]
        if isinstance(raw.get("announce"), list) else ["same"],
        "announce_channel_id": next(iter(_ids([raw.get("announce_channel_id")], 1)), None),
        "announce_message": message or None,
        "levels": [levels[xp] for xp in sorted(levels)][:MAX_LEVELS],
        "announce_card": raw.get("announce_card") is True,
        "card_background": (raw.get("card_background")
                            if raw.get("card_background") in CARD_BACKGROUNDS else "avatar"),
        "card_shade": raw.get("card_shade") if raw.get("card_shade") in CARD_SHADES else "medium",
        "card_color": _number(raw.get("card_color"), None, 0, 0xFFFFFF),
        "card_show": [part for part in CARD_PARTS if part in raw["card_show"]]
        if isinstance(raw.get("card_show"), list) else list(CARD_PARTS),
        "rewards_stack": raw.get("rewards_stack") is not False,
        "rewards_removed_on_drop": raw.get("rewards_removed_on_drop") is True,
        "multipliers": [{"role_id": role, "multiplier": value} for role, value in
                        sorted(multipliers.items(), key=lambda i: (-i[1], i[0]))
                        ][:MAX_MULTIPLIERS],
        "excluded_channel_ids": _ids(raw.get("excluded_channel_ids"), MAX_EXCLUDED),
        "excluded_role_ids": _ids(raw.get("excluded_role_ids"), MAX_EXCLUDED),
        "reset_on_leave": raw.get("reset_on_leave") is True,
        "decay_enabled": raw.get("decay_enabled") is True,
        "decay_after_days": _number(raw.get("decay_after_days"), 14, 1, 365),
        "decay_unit": unit,
        "decay_amount": _number(raw.get("decay_amount"), 50, 1,
                                100 if unit == "percent" else MAX_DECAY_XP),
        "decay_floor_level": _number(raw.get("decay_floor_level"), 0, 0, MAX_LEVELS),
    }


def scale_of(config: Dict[str, Any]) -> Scale:
    """The levels of a normalized config."""
    return Scale(level["xp"] for level in config["levels"])


def level_name(config: Dict[str, Any], level: int) -> Optional[str]:
    """The name the server gave to ``level``, if any."""
    return config["levels"][level - 1]["name"] if 0 < level <= len(config["levels"]) else None


def example_levels() -> List[Dict[str, Any]]:
    """The ready-made levels, without names nor roles."""
    return [{"xp": xp, "name": None, "role_ids": []} for xp in EXAMPLE]


def sample_scale(config: Dict[str, Any]) -> Scale:
    """The server's levels to show an example of, else the ready-made ones."""
    scale = scale_of(config)
    return scale if scale.last else Scale(EXAMPLE)


# --------------------------------------------------------------------------- #
# Level-up message
# --------------------------------------------------------------------------- #

def level_up_values(config: Dict[str, Any], member: Any, guild: Any, level: int, xp: int,
                    locale: str) -> Dict[str, str]:
    """Placeholder name -> value."""
    name = level_name(config, level)
    return {"user": member.mention, "username": discord.utils.escape_markdown(
                getattr(member, "display_name", None) or member.name),
            "level": str(level),
            "level_name": discord.utils.escape_markdown(name) if name else t(
                "modules.levels.config.levels.at", locale=locale, level=level),
            "xp": str(xp), "server": guild.name}


def render_message(template: str, values: Dict[str, str]) -> str:
    # Plain replacement, never str.format: the text is typed by people.
    for name, value in values.items():
        template = template.replace(f"{{{name}}}", value)
    return template


def level_up_template(config: Dict[str, Any], level: int, locale: str, *, private: bool = False) -> str:
    """The server's own text, else Moddy's (which names the server in a DM)."""
    return config.get("announce_message") or t(
        "modules.levels.level_up." + ("default_dm" if private else "default")
        + ("_named" if level_name(config, level) else ""), locale=locale)


def build_level_up_view(config: Dict[str, Any], member: Any, guild: Any, level: int, xp: int,
                        roles: List[Any], locale: str, *, with_card: bool = False,
                        private: bool = False) -> ui.LayoutView:
    template = level_up_template(config, level, locale, private=private)
    lines = [render_message(
        template, level_up_values(config, member, guild, level, xp, locale))]
    if roles:
        lines.append("-# " + t("modules.levels.level_up.roles", locale=locale, count=len(roles),
                               # A role mention means nothing outside its server.
                               roles=", ".join(f"`{role.name}`" if private else role.mention
                                               for role in roles)))
    view = ui.LayoutView(timeout=None)
    if with_card:  # the card already shows the avatar, and needs no container
        from utils.levels_views import CARD_NAME
        view.add_item(ui.TextDisplay("\n".join(lines)))
        view.add_item(ui.MediaGallery(discord.MediaGalleryItem(f"attachment://{CARD_NAME}")))
    else:
        view.add_item(ui.Container(
            ui.Section("\n".join(lines), accessory=ui.Thumbnail(member.display_avatar.url)),
            accent_colour=discord.Colour(COLORS["primary"])))
    return view


async def draw_level_up(bot, config: Dict[str, Any], member: Any, guild: Any, level: int,
                        xp: int, locale: str) -> Optional[bytes]:
    """The level card, when the server wants it with its level-up messages."""
    if not config["announce_card"]:
        return None
    from utils.levels_views import draw_level
    try:
        row = await bot.db.levels.get(guild.id, member.id)
        info = {"xp": xp, "rank": row["rank"], "progress": sample_scale(config).progress(xp)}
        return await draw_level(bot, member, info, config, locale)
    except Exception:  # noqa: BLE001 - the picture never costs the message
        logger.warning("Level card not drawn in %s", guild.id, exc_info=True)
        return None


def level_up_message(config: Dict[str, Any], member: Any, guild: Any, channel: Any, level: int,
                     xp: int, roles: List[Any], locale: str,
                     card: Optional[bytes]) -> Dict[str, Any]:
    """The ``send()`` arguments of a level-up message in ``channel``."""
    if card and not can_act_in(channel, guild.me, [*ANNOUNCE_PERMISSIONS, "attach_files"]):
        card = None
    message = {"view": build_level_up_view(config, member, guild, level, xp, roles, locale,
                                           with_card=bool(card)),
               "allowed_mentions": discord.AllowedMentions(everyone=False, roles=False,
                                                           users=[member])}
    if card:
        from utils.levels_views import level_file
        message["file"] = level_file(card)
    return message


async def send_level_up_dm(bot, config: Dict[str, Any], member: Any, guild: Any, level: int,
                           xp: int, roles: List[Any], locale: str, card: Optional[bytes],
                           view: Optional[ui.LayoutView] = None):
    """The private message, through the notification system. Reportable when the
    words are the server's."""
    from utils.levels_views import level_file
    own_words = bool(config.get("announce_message") or level_name(config, level))
    return await bot.notifications.send_dm(
        member,
        content=NotificationContent(
            title=guild.name, body=level_up_template(config, level, locale, private=True),
            accent_color=COLORS["primary"], template_id="levels.level_up"),
        source=NotificationSource.service_guild(
            "levels", guild.id,
            author=ContentAuthor.GUILD if own_words else ContentAuthor.MODDY),
        variables=level_up_values(config, member, guild, level, xp, locale),
        view=view or build_level_up_view(config, member, guild, level, xp, roles, locale,
                                         with_card=bool(card), private=True),
        files=[level_file(card)] if card else None, locale=locale)


# --------------------------------------------------------------------------- #
# Module
# --------------------------------------------------------------------------- #

class LevelsModule(ModuleBase):
    """XP, levels and reward roles for active members."""

    MODULE_ID = MODULE_ID
    MODULE_NAME = "Levels"
    MODULE_DESCRIPTION = "XP, niveaux et rôles de récompense pour les membres actifs"
    MODULE_EMOJI = LEADERBOARD
    MODULE_ORDER = 55
    CONFIG_SCHEMA = LevelsConfig
    CONFIG_DELETABLE = True
    # Counting XP needs no permission. Manage Roles (reward roles) and Manage
    # Server (reading invitations) are checked by validate_config, only when
    # the config uses them: a server whose levels give no role never has to grant them.
    REQUIRED_BOT_PERMISSIONS: List[str] = []

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.config = self.get_default_config()
        self.scale = scale_of(self.config)
        self._checked: Set[int] = set()

    # ----------------------------------------------------------------- #
    # Configuration
    # ----------------------------------------------------------------- #

    def get_default_config(self) -> Dict[str, Any]:
        return normalize_config(None)

    def config_for_schema(self, stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        config = normalize_config(stored)
        config.pop("state", None)
        config.pop("app", None)
        return config

    @classmethod
    def channel_requirements(cls, config: Dict[str, Any]) -> Dict[int, List[str]]:
        if "channel" not in ((config or {}).get("announce") or ()):
            return {}
        return channel_map((config.get("announce_channel_id"), ANNOUNCE_PERMISSIONS))

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        self.config = normalize_config(config_data)
        # An empty stored config is a deleted one: this module is opt-in.
        self.enabled = bool(config_data)
        self.scale = scale_of(self.config)
        self._checked = set()   # members whose roles were compared with these levels
        return True

    async def validate_config(self, config_data: Dict[str, Any]) -> Tuple[bool, Optional[str]]:
        from utils.guild_language import guild_locale

        guild = self.bot.get_guild(self.guild_id)
        locale = await guild_locale(self.bot, self.guild_id)

        def refuse(key: str, **values) -> Tuple[bool, str]:
            return False, t(f"modules.levels.errors.{key}", locale=locale, **values)

        problem = src.find_problem(config_data.get("sources"))
        if problem is not None:
            if not problem.source:
                return refuse("invalid")
            return refuse("source_range",
                          source=t(f"activity.sources.{problem.source}.name", locale=locale),
                          field=t(f"activity.fields.{problem.field}", locale=locale),
                          min=problem.minimum, max=problem.maximum)

        ranges = {"decay_after_days": (1, 365), "decay_floor_level": (0, MAX_LEVELS),
                  "decay_amount": (1, 100 if config_data.get("decay_unit") == "percent"
                                   else MAX_DECAY_XP)}
        for key, (low, high) in ranges.items():
            value = config_data.get(key)
            if value is not None and (isinstance(value, bool) or not isinstance(value, int)
                                      or not low <= value <= high):
                return refuse("range", field=t(f"modules.levels.fields.{key}", locale=locale),
                              min=low, max=high)

        config = normalize_config(config_data)
        for key, limit in (("levels", MAX_LEVELS), ("multipliers", MAX_MULTIPLIERS),
                           ("excluded_channel_ids", MAX_EXCLUDED),
                           ("excluded_role_ids", MAX_EXCLUDED)):
            raw = config_data.get(key) or []
            if not isinstance(raw, list):
                return refuse("invalid")
            if len(raw) > limit:
                return refuse("too_many", field=t(f"modules.levels.fields.{key}", locale=locale),
                              max=limit)
            if len(config[key]) != len(raw):
                # A malformed or duplicated entry normalize_config had to drop.
                return refuse("duplicate", field=t(f"modules.levels.fields.{key}", locale=locale))

        if any(len(level.get("name") or "") > MAX_LEVEL_NAME
               for level in config_data.get("levels") or []):
            return refuse("level_name", max=MAX_LEVEL_NAME)
        if any(isinstance(level.get("role_ids") or [], list) is False
               or len(level.get("role_ids") or []) > MAX_LEVEL_ROLES
               for level in config_data.get("levels") or []):
            return refuse("too_many", field=t("modules.levels.fields.level_roles", locale=locale),
                          max=MAX_LEVEL_ROLES)

        if guild is None:
            return refuse("guild_not_found")

        if "channel" in config["announce"]:
            channel = guild.get_channel(config["announce_channel_id"] or 0)
            if channel is None:
                return refuse("announce_channel")
            error = channel_validation_error(channel, guild, ANNOUNCE_PERMISSIONS, locale)
            if error:
                return False, error

        # A deleted role gives nothing and blocks nothing: the panel shows it.
        roles = list(dict.fromkeys(role for level in config["levels"]
                                   for role in level["role_ids"] if guild.get_role(role)))
        if roles:
            if guild.me is not None and not guild.me.guild_permissions.manage_roles:
                return refuse("manage_roles")
            error = role_assignment_error(guild, roles, locale)
            if error:
                return False, error
        if (src.is_on("invite", config["sources"]["invite"]) and guild.me is not None
                and not guild.me.guild_permissions.manage_guild):
            return refuse("manage_guild")
        return True, None

    async def on_state_change(self, old: str, new: str) -> None:
        """Nobody was watched during a pause: nobody was inactive either."""
        if old == STATE_PAUSED and new == STATE_ACTIVE:
            await self.bot.db.levels.touch_all(self.guild_id)

    async def after_config_change(self, previous: Dict[str, Any]) -> None:
        """Turning the inactivity loss on starts everyone's clock now: until
        then, silence cost nothing and was not always recorded."""
        if self.config["decay_enabled"] and not normalize_config(previous)["decay_enabled"]:
            await self.bot.db.levels.touch_all(self.guild_id)

    # ----------------------------------------------------------------- #
    # Earning
    # ----------------------------------------------------------------- #

    def wants_activity(self, source: str) -> bool:
        if src.is_on(source, self.config["sources"][source]):
            return True
        return self.config["decay_enabled"] and src.SOURCES[source].proves_presence

    def multiplier_for(self, member: Any) -> float:
        """The best multiplier of the member's roles (they never add up)."""
        owned = {role.id for role in member.roles}
        return max((m["multiplier"] for m in self.config["multipliers"]
                    if m["role_id"] in owned), default=1.0)

    async def on_activity(self, event: ActivityEvent) -> None:
        if not self.enabled:
            return
        activity = self.bot.activity_rewards
        settings = self.config["sources"][event.source]
        present = src.SOURCES[event.source].proves_presence
        gained = 0
        if (src.is_on(event.source, settings)
                and not is_excluded(self.config, event.member, event.channel)
                and await activity.accept(MODULE_ID, event, settings)):
            gained = round(src.roll(event.source, settings, event.units)
                           * self.multiplier_for(event.member))
        if gained <= 0:
            # Active all the same: once an hour is enough for a clock in days.
            if present and activity.cooldown(
                    (MODULE_ID, "seen", self.guild_id, event.member.id), 3600):
                await self.bot.db.levels.touch(self.guild_id, event.member.id)
            return
        before, after = await self.bot.db.levels.add_xp(
            self.guild_id, event.member.id, gained, cap=XP_CEILING, active=present)
        await self.apply_change(event.member, before, after, channel=event.channel,
                                message=event.message, announce=True)

    # ----------------------------------------------------------------- #
    # Consequences of an XP change
    # ----------------------------------------------------------------- #

    async def apply_change(self, member: discord.Member, before: int, after: int, *,
                           channel: Any = None, message: Any = None,
                           announce: bool = False) -> None:
        """Reward roles, message and ``on_level_up`` event after XP moved."""
        old, new = self.scale.level_for(before), self.scale.level_for(after)
        if old == new:
            # The levels may have changed since the member's last level-up:
            # checked once per member, so a role removed by hand stays removed.
            if after >= before and new and member.id not in self._checked:
                self._checked.add(member.id)
                await self.sync_roles(member, new)
            return
        self._checked.add(member.id)
        added = await self.sync_roles(member, new, dropped=new < old)
        if new < old:
            return
        self.count("level_up", new - old)
        if announce:
            await self._announce(member, new, after, added, channel, message)
        await self.bot.activity_rewards.level_up(LevelUp(member.guild, member, old, new))

    async def sync_roles(self, member: discord.Member, level: int, *,
                         dropped: bool = False) -> List[discord.Role]:
        """Give the roles of ``level``, take back the ones it no longer gives.
        Returns the roles really added. Silent when Discord refuses."""
        levels = self.config["levels"]
        giving = [entry["role_ids"] for entry in levels[:level] if entry["role_ids"]]
        above = [role for entry in levels[level:] for role in entry["role_ids"]]
        removes = self.config["rewards_removed_on_drop"]
        if not (giving or above) or (dropped and not removes):
            return []
        guild = member.guild
        if guild.me is None or not guild.me.guild_permissions.manage_roles:
            return []
        earned = {role for roles in giving for role in roles}
        stack = self.config["rewards_stack"]
        wanted = earned if stack or not giving else set(giving[-1])
        lost = set() if stack else set(earned)
        if dropped:
            lost |= set(above)
        owned = {role.id for role in member.roles}

        def usable(role_ids) -> List[discord.Role]:
            return [guild.get_role(r) for r in role_ids
                    if role_assignment_problem(guild, r) is None]

        to_add = usable(wanted - owned)
        to_remove = usable((lost - wanted) & owned)
        try:
            if to_remove:
                await member.remove_roles(*to_remove, reason="Moddy Levels")
            if to_add:
                await member.add_roles(*to_add, reason="Moddy Levels")
        except discord.HTTPException as exc:  # Forbidden, NotFound (just left)
            logger.info("Reward roles of %s not updated in %s: %s", member.id, guild.id, exc)
            return []
        return to_add

    async def _announce(self, member: discord.Member, level: int, xp: int,
                        roles: List[discord.Role], channel: Any, message: Any) -> None:
        """Every way the server picked, each one on its own: a closed DM or a
        missing permission never costs the others."""
        modes, guild = self.config["announce"], member.guild
        if is_importing(guild.id):  # levels brought over from Manage are not new
            return
        if "reaction" in modes and message is not None:
            await self._react(message, level)
        channels = {}
        for mode, target in (("same", channel),
                             ("channel", guild.get_channel(
                                 self.config["announce_channel_id"] or 0))):
            if mode in modes and target is not None and can_act_in(
                    target, guild.me, ANNOUNCE_PERMISSIONS):
                channels[target.id] = target   # once when both are the same
        if not channels and "dm" not in modes:
            return

        from utils.guild_language import guild_locale
        locale = await guild_locale(self.bot, guild)
        card = await draw_level_up(self.bot, self.config, member, guild, level, xp, locale)
        for target in channels.values():
            try:
                await target.send(**level_up_message(self.config, member, guild, target, level,
                                                     xp, roles, locale, card))
            except discord.HTTPException as exc:
                logger.info("Level-up message not sent in %s: %s", guild.id, exc)
        if "dm" in modes:
            await send_level_up_dm(self.bot, self.config, member, guild, level, xp, roles,
                                   locale, card)

    async def _react(self, message: Any, level: int) -> None:
        if not can_act_in(message.channel, message.guild.me, REACTION_PERMISSIONS):
            return
        emojis = getattr(self.bot, "level_up_reactions", None)
        emoji = await emojis.get(name_for(level, self.scale.last)) if emojis else None
        if emoji is None:
            return
        try:
            await message.add_reaction(emoji)
        except discord.HTTPException as exc:  # deleted, or the member blocked Moddy
            logger.debug("Level-up reaction not added in %s: %s", message.guild.id, exc)

    # ----------------------------------------------------------------- #
    # Members coming and going, inactivity
    # ----------------------------------------------------------------- #

    async def on_member_join(self, member: discord.Member) -> None:
        await self.bot.db.levels.set_present(self.guild_id, member.id, True)

    async def on_member_remove(self, member: discord.Member) -> None:
        if self.config["reset_on_leave"]:
            await self.bot.db.levels.delete(self.guild_id, member.id)
        else:
            await self.bot.db.levels.set_present(self.guild_id, member.id, False)

    async def decay(self) -> int:
        """One pass of inactivity loss. Returns how many members lost XP."""
        config = self.config
        if not self.enabled or not config["decay_enabled"]:
            return 0
        rows = await self.bot.db.levels.decay(
            self.guild_id, after_days=config["decay_after_days"], amount=config["decay_amount"],
            percent=config["decay_unit"] == "percent",
            floor_xp=self.scale.xp_for(config["decay_floor_level"]), limit=DECAY_BATCH)
        if config["rewards_removed_on_drop"] and any(e["role_ids"] for e in config["levels"]):
            from utils.members import get_or_fetch_member
            guild = self.bot.get_guild(self.guild_id)
            for row in rows:
                if self.scale.level_for(row["after"]) < self.scale.level_for(row["before"]):
                    member = await get_or_fetch_member(guild, row["member_id"])
                    if member is not None:
                        await self.apply_change(member, row["before"], row["after"])
        return len(rows)


# --------------------------------------------------------------------------- #
# Test send (/config "Send a test" button, modules/configs/_test_send.py)
# --------------------------------------------------------------------------- #

async def send_test(bot, guild: discord.Guild, member: discord.Member, ref: str, locale: str):
    """Post the level-up message as if ``member`` had just reached a middle level.

    ``ref``: the channel the panel is open in, used when level-ups are
    announced where they happen."""
    from modules.configs._test_send import TestResult, add_test_marker

    config = normalize_config(await bot.module_manager.get_module_config(guild.id, MODULE_ID))
    modes, scale = config["announce"], sample_scale(config)
    level = (scale.last + 1) // 2
    xp = scale.xp_for(level)
    card = await draw_level_up(bot, config, member, guild, level, xp, locale)
    if "dm" in modes and not {"channel", "same"} & set(modes):
        view = build_level_up_view(config, member, guild, level, xp, [], locale,
                                   with_card=bool(card), private=True)
        add_test_marker(view, member, locale)
        result = await send_level_up_dm(bot, config, member, guild, level, xp, [], locale, card,
                                        view)
        return TestResult("dm_closed" if result.forbidden else
                          "sent_dm" if result.delivered else "failed")

    channel_id = config["announce_channel_id"] if "channel" in modes else int(
        ref if ref.isdigit() else 0)
    channel = guild.get_channel_or_thread(channel_id or 0)
    if channel is None:
        return TestResult("channel_missing", channel_id)
    if not can_act_in(channel, guild.me, ANNOUNCE_PERMISSIONS):
        return TestResult("no_permission", channel.id)
    message = level_up_message(config, member, guild, channel, level, xp, [], locale, card)
    add_test_marker(message["view"], member, locale)
    try:
        await channel.send(**message)
    except discord.Forbidden:
        return TestResult("no_permission", channel.id)
    except discord.NotFound:
        return TestResult("channel_missing", channel.id)
    return TestResult("sent_channel", channel.id)
