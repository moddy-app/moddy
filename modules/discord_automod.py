"""
Discord AutoMod module — the server's native AutoMod, set up from Moddy.

It sits next to ``automod_ai`` (Moddy's own AI moderation) and never touches it:
this module writes rules into *Discord's* AutoMod, which blocks a message
before anyone sees it, and adds what Discord cannot do — a sanction per rule,
sanctions that escalate, rules that read the message (flood, duplicates,
capitals, emojis, repeats, tokens, files) and the anti-raid.

- ``core/nativeautomod/rules.py``                — protections and rule contents (pure)
- ``services/discord_automod_service.py``   — creating the rules, sanctions
- ``core/nativeautomod/filters.py``              — the rules Moddy applies (pure)
- ``services/discord_automod_filters.py``   — reading and removing messages
- ``modules/configs/discord_automod_config.py`` — the /config screens

Rules are written only when the configuration changes (save, pause, dashboard
push, deletion), never at boot. See docs/features/DISCORD_AUTOMOD.md.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from modules.module_manager import (
    EXTERNAL_DELETED, STATE_PAUSED, ModuleBase,
)
from core.nativeautomod import antiraid, filters
from core.nativeautomod import rules as core
from utils.bot_permissions import missing_guild_permissions, permission_name
from utils.emojis import SHIELD
from utils.i18n import t

logger = logging.getLogger("moddy.modules.discord_automod")

MODULE_ID = "discord_automod"

_ACTION_PERMISSIONS = {"mute": "moderate_members", "kick": "kick_members",
                       "ban": "ban_members"}


class SanctionSchema(BaseModel):
    """What every rule carries: its action and its own exemptions."""

    model_config = ConfigDict(extra="allow")

    action: Optional[Literal["delete", "warn", "mute", "kick", "ban"]] = Field(
        None, description="delete only blocks or removes the message; the others also "
                          "sanction the member.")
    duration_seconds: Optional[int] = Field(
        None, ge=0, le=filters.MAX_BAN_SECONDS,
        description="mute (28 days at most) or ban length (ban: 0 = permanent).")
    exempt_role_ids: Optional[List[int]] = Field(
        None, max_length=core.MAX_EXEMPT_ROLES, description="Roles this rule ignores.")
    exempt_channel_ids: Optional[List[int]] = Field(
        None, max_length=core.MAX_EXEMPT_CHANNELS,
        description="Channels and categories this rule ignores.")


class ProtectionSchema(SanctionSchema):

    enabled: bool = Field(False, description="Whether this protection's Discord rule exists.")
    message: Optional[str] = Field(
        None, max_length=core.MAX_MESSAGE_LENGTH,
        description="Shown to the member whose message is blocked (empty = default text).",
        json_schema_extra={"free_text": True})
    words: Optional[List[str]] = Field(
        None, max_length=core.MAX_WORDS, description="Banned words (words and profiles).")
    allowed: Optional[List[str]] = Field(
        None, max_length=core.MAX_ALLOWED,
        description="Never blocked: words, invite codes (invites) or domains (links).")
    partial: Optional[bool] = Field(None, description="words: also match inside other words.")
    anti_bypass: Optional[bool] = Field(
        None, description="words: also match look-alike characters and separators.")
    limit: Optional[int] = Field(
        None, ge=1, le=core.MAX_MENTION_LIMIT, description="mentions: mentions allowed per message.")
    raid_protection: Optional[bool] = Field(None, description="mentions: Discord raid protection.")
    categories: Optional[List[Literal["profanity", "sexual_content", "slurs"]]] = Field(
        None, description="presets: Discord word lists to apply.")


class StepSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    id: str = Field("", max_length=64, description="Entry id.")
    count: int = Field(3, ge=1, le=core.MAX_STEP_COUNT,
                       description="Blocked messages that trigger the step.")
    action: Literal["warn", "mute", "kick", "ban"] = Field("warn", description="Sanction.")
    duration_seconds: int = Field(
        0, ge=0, le=365 * 86400, description="mute / ban length (ban: 0 = permanent).")


class EscalationSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    window_minutes: int = Field(
        core.DEFAULT_WINDOW, ge=1, le=core.WINDOW_CHOICES[-1],
        description="Blocks older than this no longer count.")
    steps: List[StepSchema] = Field(
        default_factory=list, max_length=core.MAX_STEPS,
        description="Sanctions applied as the same member keeps being blocked.")


class DetectionSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    enabled: bool = Field(False, description="Whether this detection watches new arrivals.")
    joins: Optional[int] = Field(
        None, ge=1, le=antiraid.MAX_JOINS, description="Arrivals that trip it.")
    seconds: Optional[int] = Field(
        None, ge=antiraid.MIN_SECONDS, le=antiraid.MAX_SECONDS,
        description="Time window the arrivals are counted over.")
    action: Optional[Literal["alert", "kick", "lockdown"]] = Field(
        None, description="alert only, kick the accounts, or lock the server.")
    max_age_days: Optional[int] = Field(
        None, ge=1, le=antiraid.MAX_AGE_DAYS,
        description="young_accounts: accounts created less than this many days ago.")


class LockdownSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    minutes: int = Field(
        antiraid.DEFAULT_DURATION, ge=0, le=antiraid.MAX_DURATION,
        description="Lockdown length (0 = until lifted by hand).")
    pause_invites: bool = Field(True, description="Pause the server invites.")
    lock_channels: bool = Field(True, description="Stop @everyone writing.")
    kick_new_joins: bool = Field(False, description="Kick members arriving during it.")


def _threshold(rule: str, name: str, description: str):
    _, low, high = filters.THRESHOLDS[rule][name]
    return Field(None, ge=low, le=high, description=description)


class FilterSchema(SanctionSchema):
    enabled: bool = Field(False, description="Whether Moddy applies this rule.")


class FloodSchema(FilterSchema):
    messages: Optional[int] = _threshold("flood", "messages", "Messages that trip it.")
    seconds: Optional[int] = _threshold("flood", "seconds", "Within this many seconds.")


class DuplicateSchema(FilterSchema):
    messages: Optional[int] = _threshold(
        "duplicate", "messages", "Times the same message is sent.")
    seconds: Optional[int] = _threshold("duplicate", "seconds", "Within this many seconds.")


class CapsSchema(FilterSchema):
    percent: Optional[int] = _threshold("caps", "percent", "Share of capitals that trips it.")
    min_length: Optional[int] = _threshold(
        "caps", "min_length", "Shorter messages (in letters) are ignored.")


class EmojisSchema(FilterSchema):
    max: Optional[int] = _threshold("emojis", "max", "Emojis allowed per message.")


class RepeatedSchema(FilterSchema):
    max: Optional[int] = _threshold(
        "repeated", "max", "Times one character may follow itself.")


class FiltersSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    flood: FloodSchema = Field(default_factory=FloodSchema, description="Messages too fast.")
    duplicate: DuplicateSchema = Field(
        default_factory=DuplicateSchema, description="The same message again and again.")
    caps: CapsSchema = Field(default_factory=CapsSchema, description="Too many capitals.")
    emojis: EmojisSchema = Field(default_factory=EmojisSchema, description="Too many emojis.")
    repeated: RepeatedSchema = Field(
        default_factory=RepeatedSchema, description="One character repeated.")
    tokens: FilterSchema = Field(
        default_factory=FilterSchema, description="Discord tokens posted in clear.")
    files: FilterSchema = Field(
        default_factory=FilterSchema, description="Executable attachments.")


class AntiraidSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    mass_join: DetectionSchema = Field(
        default_factory=DetectionSchema, description="Join waves.")
    young_accounts: DetectionSchema = Field(
        default_factory=DetectionSchema, description="Freshly created accounts.")
    suspicious: DetectionSchema = Field(
        default_factory=DetectionSchema, description="Arrivals sharing an avatar or a name.")
    lockdown: LockdownSchema = Field(
        default_factory=LockdownSchema, description="What a lockdown does.")
    ping_role_id: Optional[int] = Field(
        None, description="Role mentioned by the raid alert.")


class DiscordAutomodSchema(BaseModel):
    model_config = ConfigDict(extra="allow")

    alert_channel_id: Optional[int] = Field(
        None, description="Channel where Discord posts its AutoMod alerts.")
    exempt_role_ids: List[int] = Field(
        default_factory=list, max_length=core.MAX_EXEMPT_ROLES,
        description="Roles Moddy's rules ignore.")
    exempt_channel_ids: List[int] = Field(
        default_factory=list, max_length=core.MAX_EXEMPT_CHANNELS,
        description="Channels Moddy's rules ignore.")
    protections: Dict[Literal["words", "invites", "links", "scams", "mentions", "spam",
                              "presets", "profiles"], ProtectionSchema] = Field(
        default_factory=dict, description="One Discord AutoMod rule per protection.")
    escalation: EscalationSchema = Field(
        default_factory=EscalationSchema, description="Sanctions for repeated blocks.")
    antiraid: AntiraidSchema = Field(
        default_factory=AntiraidSchema, description="Join waves and server lockdown.")
    filters: FiltersSchema = Field(
        default_factory=FiltersSchema, description="Rules Moddy applies to messages.")


def sanction_permissions(config: Dict[str, Any]) -> List[str]:
    """Guild permissions the sanctions of a ``normalize``d config need."""
    rules = [*config["protections"].values(), *config["filters"].values()]
    actions = {r["action"] for r in rules if r["enabled"]}
    actions |= {s["action"] for s in config["escalation"]["steps"]}
    return sorted({_ACTION_PERMISSIONS[a] for a in actions if a in _ACTION_PERMISSIONS})


def antiraid_permissions(config: Dict[str, Any]) -> List[str]:
    """Guild permissions the switched-on detections need (``normalize``d block)."""
    actions = {config[d]["action"] for d in antiraid.DETECTIONS if config[d]["enabled"]}
    needed = set()
    if antiraid.KICK in actions:
        needed.add("kick_members")
    if antiraid.LOCKDOWN in actions:
        lockdown = config["lockdown"]
        if lockdown["lock_channels"]:
            needed.add("manage_roles")
        if lockdown["pause_invites"]:
            needed.add("manage_guild")
        if lockdown["kick_new_joins"]:
            needed.add("kick_members")
    return sorted(needed)


class DiscordAutomodModule(ModuleBase):
    """Sets up Discord's native AutoMod, escalates repeated blocks and watches
    arrivals for raids."""

    MODULE_ID = MODULE_ID
    MODULE_NAME = "Discord AutoMod"
    MODULE_DESCRIPTION = "Set up Discord's own AutoMod from Moddy"
    MODULE_EMOJI = SHIELD
    MODULE_ORDER = 11
    CONFIG_DELETABLE = True
    CONFIG_SCHEMA = DiscordAutomodSchema
    # Rule names and block messages are written into Discord in the server
    # language: a language change has to rewrite them.
    LANGUAGE_DEPENDENT_MESSAGES = True
    # Manage Server: create the rules, receive their executions, pause invites.
    # Moderate Members: a rule that times members out.
    REQUIRED_BOT_PERMISSIONS = ["manage_guild", "moderate_members"]
    SENDS_MESSAGES = False

    @classmethod
    def channel_requirements(cls, config: Dict[str, Any]) -> Dict[int, List[str]]:
        # Only Moddy's own cards need writing there: Discord posts its
        # AutoMod alerts without any permission of ours.
        normalized = core.normalize_config(config)
        channel_id = normalized["alert_channel_id"]
        if channel_id and (antiraid.any_enabled(normalized["antiraid"])
                           or filters.any_enabled(normalized["filters"])):
            return {channel_id: ["view_channel", "send_messages"]}
        return {}

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.config = core.default_config()

    # -- Configuration ------------------------------------------------------ #

    def get_default_config(self) -> Dict[str, Any]:
        return core.default_config()

    def config_for_schema(self, stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        return core.normalize_config(stored)

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        try:
            self.config = core.normalize_config(config_data)
            # The escalation only runs on rules that exist.
            self.enabled = (any(p["enabled"] for p in self.config["protections"].values())
                            or filters.any_enabled(self.config["filters"])
                            or antiraid.any_enabled(self.config["antiraid"]))
            return True
        except Exception as e:
            logger.error(f"Error loading discord_automod config: {e}", exc_info=True)
            return False

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        from utils.guild_language import guild_locale

        locale = await guild_locale(self.bot, self.guild_id)
        steps = (config_data.get("escalation") or {}).get("steps") or []
        if len(steps) > core.MAX_STEPS:
            return False, t("modules.discord_automod.errors.too_many_steps",
                            locale=locale, max=core.MAX_STEPS)
        guild = self.bot.get_guild(self.guild_id) if self.bot else None
        if guild is None or guild.me is None:
            return True, None
        channel_id = config_data.get("alert_channel_id")
        if channel_id and guild.get_channel(int(channel_id)) is None:
            return False, t("modules.discord_automod.errors.channel_not_found", locale=locale)
        normalized = core.normalize_config(config_data)
        needed = sanction_permissions(normalized)
        missing = missing_guild_permissions(guild, needed) if needed else []
        if missing:
            return False, t("modules.discord_automod.errors.escalation_permissions",
                            locale=locale,
                            permissions=", ".join(permission_name(p, locale) for p in missing))
        if filters.any_enabled(normalized["filters"]):
            missing = missing_guild_permissions(guild, ["manage_messages"])
            if missing:
                return False, t("modules.discord_automod.errors.filter_permissions",
                                locale=locale,
                                permissions=", ".join(permission_name(p, locale)
                                                      for p in missing))
        missing = missing_guild_permissions(guild, antiraid_permissions(normalized["antiraid"]))
        if missing:
            return False, t("modules.discord_automod.errors.antiraid_permissions",
                            locale=locale,
                            permissions=", ".join(permission_name(p, locale) for p in missing))
        return True, None

    # -- Keeping Discord in step -------------------------------------------- #

    async def apply_rules(self) -> Dict[str, str]:
        """Write the current configuration into Discord's AutoMod."""
        from services.discord_automod_service import get_service

        guild = self.bot.get_guild(self.guild_id)
        if guild is None:
            return {}
        return await get_service(self.bot).reconcile(
            guild, self.config, paused=self.state == STATE_PAUSED or self.is_force_paused)

    async def after_config_change(self, previous: Optional[Dict[str, Any]]) -> None:
        await self.apply_rules()

    async def on_external_config_change(self, action: str) -> Dict[str, Any]:
        if action == EXTERNAL_DELETED:
            await self._lift_lockdown()
            return {"removed": await self._remove_rules()}
        return {"rules": await self.apply_rules()}

    async def on_state_change(self, old: str, new: str) -> None:
        # A paused module must not leave the server locked behind it.
        if new == STATE_PAUSED:
            await self._lift_lockdown()
        await self.apply_rules()

    async def on_config_deleted(self) -> None:
        await self._lift_lockdown()
        await self._remove_rules()

    async def _lift_lockdown(self) -> None:
        from services.antiraid_service import get_service

        guild = self.bot.get_guild(self.guild_id)
        if guild is not None:
            await get_service(self.bot).lift_lockdown(guild)

    async def _remove_rules(self) -> int:
        from services.discord_automod_service import get_service

        guild = self.bot.get_guild(self.guild_id)
        return await get_service(self.bot).remove_all(guild) if guild else 0

    # -- Events -------------------------------------------------------------- #

    async def on_member_join(self, member) -> bool:
        """Anti-raid. True when the member was removed: nothing else should
        greet or screen them."""
        from services.antiraid_service import get_service

        # Not ``self.enabled``: a lockdown started by hand also turns new
        # arrivals away, with no detection switched on.
        if self.state == STATE_PAUSED or self.is_force_paused:
            return False
        outcome = await get_service(self.bot).handle_join(member, self.config["antiraid"])
        if outcome is None:
            return False
        if outcome.hits:
            self.count("antiraid")
        return outcome.removed_newest

    async def on_message(self, message, *, edited: bool = False) -> bool:
        """Moddy's own rules. True when the message was taken: nothing else,
        ``automod_ai`` included, should handle it."""
        if self.state == STATE_PAUSED or self.is_force_paused \
                or not filters.any_enabled(self.config["filters"]):
            return False
        from services.discord_automod_filters import get_service

        taken = await get_service(self.bot).handle_message(message, self.config, edited=edited)
        if taken:
            self.count("filter")
        return taken

    async def on_automod_action(self, execution) -> None:
        from services.discord_automod_service import get_service

        outcome = await get_service(self.bot).handle_execution(execution, self.config)
        if outcome is not None and outcome.discord_ok:
            self.count("escalation")
