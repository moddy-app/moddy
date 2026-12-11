"""
Shades module — Moddy as a conversational character (docs/features/shades/).

Part 1: the module exists (state, config schema, /config panel, P1-02) and
perceives messages (cogs/shades.py, P1-03); conversations arrive in P1-04.

Where it exists: only where :func:`shades.is_available` says so (global
``SHADES_ENABLED`` switch + ``SHADES_GUILD_IDS`` test servers), and only in
Moddy — never in a mini-bot. Elsewhere it is invisible (``available_in``).

Reading the config on the hot path (P1-03 onwards): :func:`get_settings`
returns the parsed :class:`shades.config.ShadesConfig` held by the cached
module instance — no SQL once the guild's modules are loaded.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, Optional

from minibots.ownership import MODDY_APP
from modules.module_manager import (
    ALL_STATES,
    EXTERNAL_DELETED,
    STATE_KEY,
    STATE_PAUSED,
    ModuleBase,
)
from shades import is_available
from shades.config import (
    ShadesConfig,
    ShadesConfigError,
    default_config,
    is_custom_shade_id,
    load_config,
    parse_config,
)
from utils.emojis import MODDY_SQUARE_MIN

logger = logging.getLogger("moddy.modules.shades")

MODULE_ID = "shades"


class ShadesModule(ModuleBase):
    """Moddy talks, uses the modules and acts on the server (PLAN §0)."""

    MODULE_ID = MODULE_ID
    MODULE_NAME = "Shades"
    MODULE_DESCRIPTION = "Moddy discute avec les membres, comme un personnage"
    MODULE_EMOJI = MODDY_SQUARE_MIN
    # Right after the moderation / community core, before the utilities.
    MODULE_ORDER = 95
    # Talking needs nothing beyond the baseline; every action checks its own
    # permissions where Discord checks them, at run time (PLAN §12, rule 12).
    REQUIRED_BOT_PERMISSIONS: list = []
    # The shade speaks but executes no action: it says what it would have done.
    SUPPORTS_SIMULATION = True
    # The config owns nothing outside its stored row in part 1.
    CONFIG_DELETABLE = True
    DEFAULT_ENABLED = False

    @classmethod
    def available_in(cls, guild_id: int, app: str = MODDY_APP) -> bool:
        # Shades only exists on Moddy (docs/features/MINIBOTS.md), and only on
        # the test servers while part 1 is being validated.
        return app == MODDY_APP and is_available(guild_id)

    @classmethod
    def stored_state(cls, config_data: Optional[Dict[str, Any]]) -> str:
        # A stored config WITHOUT a state (hand-written, an old dashboard push)
        # stays paused: the generic rule ("absent = active") would switch the
        # shade on without anybody choosing it.
        # Same for an unknown value (the generic rule reads a typo as active).
        if config_data and config_data.get(STATE_KEY) not in ALL_STATES:
            return STATE_PAUSED
        return super().stored_state(config_data)

    def __init__(self, bot, guild_id: int):
        super().__init__(bot, guild_id)
        self.settings: ShadesConfig = ShadesConfig()

    # ----------------------------------------------------------------- #
    # Configuration
    # ----------------------------------------------------------------- #

    def get_default_config(self) -> Dict[str, Any]:
        return default_config()

    async def load_config(self, config_data: Dict[str, Any]) -> bool:
        settings, error = load_config(config_data)
        if error is not None:
            logger.warning(f"Invalid stored shades config in guild {self.guild_id}: "
                           f"{error.code}")
            self.enabled = False
            return False
        self.config = config_data
        self.settings = settings
        # Pause / resume is the generic module state (apply_state).
        self.enabled = True
        return True

    async def validate_config(self, config_data: Dict[str, Any]) -> tuple[bool, Optional[str]]:
        from utils.guild_language import guild_locale
        from utils.i18n import t

        locale = await guild_locale(self.bot, self.guild_id) if self.bot else "en-US"
        try:
            settings = parse_config(config_data)
        except ShadesConfigError as exc:
            return False, t(f"modules.shades.errors.{exc.code}", locale=locale, **exc.params)

        if is_custom_shade_id(settings.shade_id):
            # A custom shade only through a deployment made by its owner
            # (shades/custom/manage.py): never by writing an id here.
            repo = getattr(getattr(self.bot, "db", None), "custom_shades", None)
            deployment = None
            if repo is not None:
                try:
                    deployment = await repo.deployment(self.guild_id)
                except Exception as exc:  # noqa: BLE001
                    logger.warning(f"shade deployment unreadable in {self.guild_id}: {exc}")
            if not (deployment and deployment.get("active")
                    and str(deployment.get("shade_id")) == settings.shade_id):
                return False, t("modules.shades.errors.invalid_shade", locale=locale)

        initiative_settings = None
        if any(config_data.get(k) is not None for k in ("initiative", "staff_channel", "ask_role")):
            # P2-10 keys, validated only when present (the module is imported then).
            from shades import initiative
            try:
                initiative_settings = initiative.parse(config_data)
            except initiative.SettingsError as exc:
                return False, t(f"modules.shades.errors.{exc.code}", locale=locale, **exc.params)

        if config_data.get("triggers") is not None or "triggers_on_own" in config_data:
            # P2-11 keys, validated only when present (the module is imported then).
            from shades import triggers
            try:
                triggers.parse_stored(config_data.get("triggers"))
            except triggers.TriggerError as exc:
                return False, t(f"modules.shades.errors.{exc.code}", locale=locale)
            if not isinstance(config_data.get("triggers_on_own", False), bool):
                return False, t("modules.shades.errors.invalid_triggers", locale=locale)

        if config_data.get("wakeups") is not None:
            # P2-12 key {enabled, max_pending}, validated only when present.
            from shades import wakeups
            try:
                wakeups.validate_settings(config_data["wakeups"])
            except wakeups.WakeupError:
                return False, t("modules.shades.errors.invalid_wakeups", locale=locale)

        if config_data.get("events") is not None:
            # P2-13 key {enabled, on_own, max_subscriptions}, validated only when present.
            from shades import events
            try:
                events.validate_settings(config_data["events"])
            except events.EventError:
                return False, t("modules.shades.errors.invalid_events", locale=locale)

        if any(config_data.get(k) is not None for k in ("server_emojis", "gifs", "jokes")):
            # P2-14 keys (server emojis, GIF banks, jokes), validated only when present.
            from shades import expression
            try:
                expression.validate(config_data)
            except expression.ExpressionError as exc:
                return False, t(f"modules.shades.errors.invalid_{exc.key}", locale=locale)

        if config_data.get("own_key") is not None:
            # P2-18 key {enabled, on_failure}, validated only when present.
            from shades import own_key
            try:
                own_key.validate_settings(config_data["own_key"])
            except own_key.OwnKeyError:
                return False, t("modules.shades.errors.invalid_own_key", locale=locale)

        quota_settings = None
        if config_data.get("member_quotas") is not None:
            # P2-17 key, validated only when present (the module is imported then).
            from shades import quotas
            try:
                quota_settings = quotas.parse(config_data["member_quotas"])
            except quotas.QuotaError as exc:
                return False, t(f"modules.shades.errors.{exc.code}", locale=locale)

        guild = self.bot.get_guild(self.guild_id) if self.bot else None
        if guild is None:
            return True, None
        if quota_settings is not None:
            for role_id in {*quota_settings.per_member_by_role, *quota_settings.role_caps,
                            *quota_settings.role_pools, *quota_settings.exempt_roles}:
                if guild.get_role(role_id) is None:
                    return False, t("modules.shades.errors.role_not_found", locale=locale)
        if initiative_settings is not None:
            ids = list(initiative_settings.channels) + (
                [initiative_settings.staff_channel_id] if initiative_settings.staff_channel_id
                else [])
            for channel_id in ids:
                if guild.get_channel_or_thread(channel_id) is None:
                    return False, t("modules.shades.errors.channel_not_found", locale=locale,
                                    channel=f"<#{channel_id}>")
            role_id = initiative_settings.ask_role_id
            if role_id is not None and (guild.get_role(role_id) is None or role_id == guild.id):
                return False, t("modules.shades.errors.role_not_found", locale=locale)
        for name in ("ignored", "blind", "confidential"):
            for channel_id in getattr(settings.channels, name):
                if guild.get_channel_or_thread(channel_id) is None:
                    return False, t("modules.shades.errors.channel_not_found", locale=locale,
                                    channel=f"<#{channel_id}>")
        for role_id in settings.commanders.roles:
            if guild.get_role(role_id) is None:
                return False, t("modules.shades.errors.role_not_found", locale=locale)
        return True, None

    # ----------------------------------------------------------------- #
    # Lifecycle
    # ----------------------------------------------------------------- #

    async def on_state_change(self, old: str, new: str) -> None:
        logger.info(f"Shades state {old} -> {new} in guild {self.guild_id}")
        await self.invalidate_caches()
        # A custom shade (P2-09): paused = the server's own identity is back;
        # running again = the shade's identity. Background, never blocks.
        if self.bot is not None and is_custom_shade_id(self.settings.shade_id):
            from shades.custom import manage

            _spawn(self.bot, manage.on_module_state(self.bot, self.guild_id, new),
                   f"shades-identity-{self.guild_id}")

    async def on_external_config_change(self, action: str) -> Dict[str, Any]:
        await self.invalidate_caches()
        if action == EXTERNAL_DELETED:
            await self.on_config_deleted()
        return {}

    async def on_config_deleted(self) -> None:
        """The Shades config is deleted: a custom shade leaves the server (P2-09)."""
        if self.bot is not None and is_custom_shade_id(self.settings.shade_id):
            from shades.custom import manage

            _spawn(self.bot, manage.on_module_deleted(self.bot, self.guild_id),
                   f"shades-identity-{self.guild_id}")

    async def invalidate_caches(self) -> None:
        """Drop the Redis state derived from this guild's config.

        Nothing is cached yet in part 1 (P1-02); the perception and
        conversation sessions (P1-03, P1-04) hook their invalidation here.
        """


def _spawn(bot, coro, name: str) -> None:
    spawn = getattr(bot, "spawn", None)
    if spawn is not None:
        spawn(coro, name=name)
    else:
        from utils import background

        background.spawn(coro, name=name)


async def get_settings(bot, guild_id: Optional[int]) -> Optional[ShadesConfig]:
    """The guild's Shades settings, or None when the shade must stay silent.

    None when Shades is not available in the guild, never configured, paused,
    or its stored config is invalid. Reads the module manager cache: no SQL on
    the hot path once the guild's modules are loaded. Never raises.
    """
    if guild_id is None or not is_available(guild_id):
        return None
    manager = getattr(bot, "module_manager", None)
    if manager is None:
        return None
    try:
        module = await manager.get_module_instance(guild_id, MODULE_ID)
    except Exception as e:
        logger.error(f"Could not read the shades module of guild {guild_id}: {e}")
        return None
    if module is None or not module.enabled:
        return None
    return module.settings


def cached_settings(bot, guild_id: Optional[int]) -> Optional[ShadesConfig]:
    """Like :func:`get_settings`, but **never** touches the database.

    Reads only the module manager's in-memory instance: the per-message path
    (perception, routing) uses this. A cold cache (guild not loaded yet, or
    just dropped by a dashboard push) answers None — the shade misses that
    message rather than paying a query; ``cogs/shades.py`` warms the cache in
    the background.
    """
    if guild_id is None or not is_available(guild_id):
        return None
    manager = getattr(bot, "module_manager", None)
    active = getattr(manager, "active_modules", None)
    if not active:
        return None
    module = (active.get(guild_id) or {}).get(MODULE_ID)
    if module is None or not module.enabled:
        return None
    return module.settings


def cache_is_cold(bot, guild_id: int) -> bool:
    """True when the guild's modules are not loaded in memory at all."""
    manager = getattr(bot, "module_manager", None)
    return manager is not None and guild_id not in (getattr(manager, "active_modules", {}) or {})
