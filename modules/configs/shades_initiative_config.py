"""``/config`` → Shades → Initiatives and staff channel (PLAN §4.2, §4.4, §4.5, §12, P2-10).

One screen, every change saved at once (like the memory screen):

- intensity (``off`` / ``discrete`` / ``normal`` / ``chatty``; ``off`` stores
  ``initiative.enabled = false``), "revive a dead channel" (off by default),
  the channels concerned (none = every channel the shade perceives, except
  confidential ones and the staff channel);
- quiet hours (initiatives only): a button opening a Modal (start, end, time
  zone); the stored value is printed since the button shows nothing (rule 9);
- the shade's staff channel and the role to call for urgent matters;
- a "Member quotas" button next to Back (P2-17, ``shades_quotas_config.py``):
  the Shades hub is full (40 components).

Persistent (rule 8): stable ``moddy:shades:initcfg:<item>`` custom ids on a
``timeout=None`` view registered in ``utils/persistent_views.py``; Manage
Server is re-checked on every click (``check_guild_perms``). The Modal is a
documented exclusion (modals are never persistent).
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional

import discord
from discord import ui

from cogs.error_handler import BaseModal, BaseView
from modules.configs._common import ack, check_guild_perms, crumb, show
from utils.emojis import BACK, INFO, MODDY_SQUARE_MIN, TIME
from utils.i18n import i18n, t

logger = logging.getLogger("moddy.modules.shades_initiative_config")

_MODULE_ID = "shades"
_PREFIX = "moddy:shades:initcfg"
CID = {name: f"{_PREFIX}:{name}" for name in
       ("intensity", "revive", "channels", "staff", "role", "quiet", "back", "quotas")}

INTENSITY_VALUES = ("off", "discrete", "normal", "chatty")
REVIVE_VALUES = ("off", "on")

_CHANNEL_TYPES = [discord.ChannelType.text, discord.ChannelType.news,
                  discord.ChannelType.forum, discord.ChannelType.voice]


def _tc(key: str, locale: str, **kwargs) -> str:
    return t(f"modules.shades.config.initiative.{key}", locale=locale, **kwargs)


# --------------------------------------------------------------------------- #
# Pure config edits (tested)
# --------------------------------------------------------------------------- #

def _init(config: Dict[str, Any]) -> Dict[str, Any]:
    raw = config.get("initiative")
    return dict(raw) if isinstance(raw, dict) else {}


def intensity_value(config: Dict[str, Any]) -> str:
    init = _init(config or {})
    if not init.get("enabled"):
        return "off"
    value = init.get("intensity") or "discrete"
    return value if value in INTENSITY_VALUES else "discrete"


def apply_intensity(config: Dict[str, Any], value: str) -> Dict[str, Any]:
    if value not in INTENSITY_VALUES:
        return config
    init = _init(config)
    if value == "off":
        init["enabled"] = False
    else:
        init.update(enabled=True, intensity=value)
    config["initiative"] = init
    return config


def apply_revive(config: Dict[str, Any], value: str) -> Dict[str, Any]:
    if value in REVIVE_VALUES:
        init = _init(config)
        init["revive"] = value == "on"
        config["initiative"] = init
    return config


def apply_channels(config: Dict[str, Any], values: List[str]) -> Dict[str, Any]:
    init = _init(config)
    init["channels"] = [str(v) for v in values if str(v).isdigit()][:25]
    config["initiative"] = init
    return config


def apply_single(config: Dict[str, Any], key: str, values: List[str]) -> Dict[str, Any]:
    """``staff_channel`` / ``ask_role``: one id or None."""
    ids = [str(v) for v in values if str(v).isdigit()]
    config[key] = ids[0] if ids else None
    return config


def apply_quiet(config: Dict[str, Any], start: str, end: str, tz: str) -> Dict[str, Any]:
    """Empty start and end = no quiet hours."""
    init = _init(config)
    start, end, tz = (start or "").strip(), (end or "").strip(), (tz or "").strip() or "UTC"
    init["quiet_hours"] = None if not start and not end else {"start": start, "end": end,
                                                               "tz": tz}
    config["initiative"] = init
    return config


def quiet_text(config: Dict[str, Any], locale: str) -> str:
    quiet = _init(config or {}).get("quiet_hours")
    if not isinstance(quiet, dict):
        return _tc("quiet.none", locale)
    return _tc("quiet.current", locale, start=str(quiet.get("start")), end=str(quiet.get("end")),
               tz=str(quiet.get("tz") or "UTC"))


async def _save(interaction: discord.Interaction, edit) -> Optional[str]:
    """Apply ``edit(config)`` to the stored config and save; returns the note to show."""
    bot = interaction.client
    locale = i18n.get_user_locale(interaction)
    saved = await bot.module_manager.get_module_config(interaction.guild_id, _MODULE_ID)
    if not saved:
        return _tc("save_first", locale)
    config = edit(dict(saved))
    config.pop("state", None)  # the Manage panel owns the state
    ok, error = await bot.module_manager.save_module_config(
        interaction.guild_id, _MODULE_ID, config, actor_id=interaction.user.id, locale=locale)
    return _tc("saved", locale) if ok else t("modules.config.save.error", locale=locale,
                                            error=error)


class QuietHoursModal(BaseModal):
    """Start / end (HH:MM) and the time zone of the quiet hours."""

    def __init__(self, locale: str, config: Optional[Dict[str, Any]] = None):
        super().__init__(title=_tc("quiet.modal_title", locale)[:45], timeout=None)
        self.locale = locale
        quiet = _init(config or {}).get("quiet_hours") or {}
        self.start = ui.TextInput(style=discord.TextStyle.short, max_length=5, required=False,
                                  placeholder="23:00", default=quiet.get("start") or None)
        self.end = ui.TextInput(style=discord.TextStyle.short, max_length=5, required=False,
                                placeholder="08:00", default=quiet.get("end") or None)
        self.tz = ui.TextInput(style=discord.TextStyle.short, max_length=64, required=False,
                               placeholder="Europe/Paris", default=quiet.get("tz") or None)
        for key, item in (("start", self.start), ("end", self.end), ("tz", self.tz)):
            self.add_item(ui.Label(text=_tc(f"quiet.fields.{key}", locale),
                                   description=_tc(f"quiet.fields.{key}_description", locale),
                                   component=item))

    async def on_submit(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        note = await _save(interaction, lambda c: apply_quiet(c, self.start.value, self.end.value,
                                                              self.tz.value))
        await show(interaction, await ShadesInitiativeView.build(
            interaction.client, interaction.guild_id, self.locale, note=note))


class ShadesInitiativeView(BaseView):
    """Initiatives + staff channel. Persistent; auth: Manage Server on every click."""

    __persistent__ = True

    def __init__(self, bot=None, locale: str = "en-US", *, guild_id: Optional[int] = None,
                 config: Optional[Dict[str, Any]] = None, note: Optional[str] = None):
        super().__init__()  # timeout=None
        self.bot = bot
        self.locale = locale
        config = config or {}
        container = ui.Container()
        container.add_item(crumb(locale, _MODULE_ID))
        container.add_item(ui.TextDisplay(f"### {MODDY_SQUARE_MIN} {_tc('title', locale)}"))
        container.add_item(ui.TextDisplay(_tc("description", locale)))
        if note:
            container.add_item(ui.TextDisplay(f"-# {INFO} {note}"))
        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))

        self._section(container, "intensity")
        current = intensity_value(config)
        intensity = ui.Select(custom_id=CID["intensity"], min_values=1, max_values=1, options=[
            discord.SelectOption(label=_tc(f"intensity.values.{v}.label", locale)[:100],
                                 description=_tc(f"intensity.values.{v}.description", locale)[:100],
                                 value=v, default=v == current) for v in INTENSITY_VALUES])
        intensity.callback = self.on_intensity
        container.add_item(ui.ActionRow(intensity))

        self._section(container, "channels")
        channels = ui.ChannelSelect(custom_id=CID["channels"], channel_types=_CHANNEL_TYPES,
                                    min_values=0, max_values=25,
                                    placeholder=_tc("channels.placeholder", locale)[:150])
        ids = _init(config).get("channels") or []
        if ids and bot is not None:
            found = [c for c in (bot.get_channel(int(i)) for i in ids if str(i).isdigit()) if c]
            if found:
                channels.default_values = found[:25]
        channels.callback = self.on_channels
        container.add_item(ui.ActionRow(channels))

        self._section(container, "revive")
        revive_now = "on" if _init(config).get("revive") else "off"
        revive = ui.Select(custom_id=CID["revive"], min_values=1, max_values=1, options=[
            discord.SelectOption(label=_tc(f"revive.values.{v}", locale)[:100], value=v,
                                 default=v == revive_now) for v in REVIVE_VALUES])
        revive.callback = self.on_revive
        container.add_item(ui.ActionRow(revive))

        container.add_item(ui.TextDisplay(
            f"**{_tc('quiet.section_title', locale)}**\n-# {_tc('quiet.section_description', locale)}"
            f"\n{quiet_text(config, locale)}"))
        quiet = ui.Button(emoji=discord.PartialEmoji.from_str(TIME),
                          label=_tc("quiet.button", locale)[:80],
                          style=discord.ButtonStyle.secondary, custom_id=CID["quiet"])
        quiet.callback = self.on_quiet
        container.add_item(ui.ActionRow(quiet))

        container.add_item(ui.Separator(spacing=discord.SeparatorSpacing.small))
        self._section(container, "staff")
        staff = ui.ChannelSelect(custom_id=CID["staff"], channel_types=[discord.ChannelType.text],
                                 min_values=0, max_values=1,
                                 placeholder=_tc("staff.placeholder", locale)[:150])
        staff_id = config.get("staff_channel")
        if staff_id and bot is not None and str(staff_id).isdigit():
            found = bot.get_channel(int(staff_id))
            if found is not None:
                staff.default_values = [found]
        staff.callback = self.on_staff
        container.add_item(ui.ActionRow(staff))

        self._section(container, "role")
        role = ui.RoleSelect(custom_id=CID["role"], min_values=0, max_values=1,
                             placeholder=_tc("role.placeholder", locale)[:150])
        role_id = config.get("ask_role")
        if role_id and bot is not None and str(role_id).isdigit():
            guild = bot.get_guild(guild_id) if guild_id and hasattr(bot, "get_guild") else None
            found = guild.get_role(int(role_id)) if guild is not None else None
            if found is not None:
                role.default_values = [found]
        role.callback = self.on_role
        container.add_item(ui.ActionRow(role))
        self.add_item(container)

        back = ui.Button(emoji=discord.PartialEmoji.from_str(BACK),
                         label=t("modules.config.buttons.back", locale=locale),
                         style=discord.ButtonStyle.secondary, custom_id=CID["back"])
        back.callback = self.on_back
        # P2-17: member and role quotas (the hub has no room left: 40 components).
        quotas = ui.Button(emoji=discord.PartialEmoji.from_str(MODDY_SQUARE_MIN),
                           label=t("modules.shades.config.quotas.button", locale=locale)[:80],
                           style=discord.ButtonStyle.secondary, custom_id=CID["quotas"])
        quotas.callback = self.on_quotas
        self.add_item(ui.ActionRow(back, quotas))

    def _section(self, container, name: str) -> None:
        container.add_item(ui.TextDisplay(
            f"**{_tc(f'{name}.section_title', self.locale)}**\n"
            f"-# {_tc(f'{name}.section_description', self.locale)}"))

    @classmethod
    async def build(cls, bot, guild_id: int, locale: str, *,
                    note: Optional[str] = None) -> "ShadesInitiativeView":
        config = await bot.module_manager.get_module_config(guild_id, _MODULE_ID) or {}
        return cls(bot, locale, guild_id=guild_id, config=config, note=note)

    # ----------------------------------------------------------------- #
    # Callbacks (state re-read from the interaction, never from self)
    # ----------------------------------------------------------------- #

    async def _apply(self, interaction: discord.Interaction, edit) -> None:
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        note = await _save(interaction, edit)
        await show(interaction, await ShadesInitiativeView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction),
            note=note))

    @staticmethod
    def _values(interaction: discord.Interaction) -> List[str]:
        return list((interaction.data or {}).get("values") or [])

    async def on_intensity(self, interaction: discord.Interaction):
        values = self._values(interaction)
        await self._apply(interaction, lambda c: apply_intensity(c, values[0]) if values else c)

    async def on_revive(self, interaction: discord.Interaction):
        values = self._values(interaction)
        await self._apply(interaction, lambda c: apply_revive(c, values[0]) if values else c)

    async def on_channels(self, interaction: discord.Interaction):
        values = self._values(interaction)
        await self._apply(interaction, lambda c: apply_channels(c, values))

    async def on_staff(self, interaction: discord.Interaction):
        values = self._values(interaction)
        await self._apply(interaction, lambda c: apply_single(c, "staff_channel", values))

    async def on_role(self, interaction: discord.Interaction):
        values = self._values(interaction)
        await self._apply(interaction, lambda c: apply_single(c, "ask_role", values))

    async def on_quiet(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        locale = i18n.get_user_locale(interaction)
        config = await interaction.client.module_manager.get_module_config(
            interaction.guild_id, _MODULE_ID) or {}
        await interaction.response.send_modal(QuietHoursModal(locale, config))

    async def on_quotas(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        await ack(interaction)
        from modules.configs.shades_quotas_config import ShadesQuotasView

        await show(interaction, await ShadesQuotasView.build(
            interaction.client, interaction.guild_id, i18n.get_user_locale(interaction)))

    async def on_back(self, interaction: discord.Interaction):
        if not await check_guild_perms(interaction):
            return
        from modules.configs.shades_config import ShadesConfigView

        bot = interaction.client
        saved = await bot.module_manager.get_module_config(interaction.guild_id, _MODULE_ID)
        await show(interaction, ShadesConfigView(bot, interaction.guild_id, interaction.user.id,
                                                 i18n.get_user_locale(interaction),
                                                 current_config=saved))

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        return await check_guild_perms(interaction)

    @classmethod
    def register_persistent(cls, bot) -> None:
        bot.add_view(cls())
